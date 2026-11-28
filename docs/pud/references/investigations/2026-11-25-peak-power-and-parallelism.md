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

---

# Third pass (2026-11-25): the activation-rate mechanism, PRADA tested against it, HBM, and what should constrain PuD

Labels used in this pass:
- **[S]** a primary source states it (document, page).
- **[D]** derived here; the arithmetic is shown.
- **[U]** unknown or not obtained.
- **[M]** measured in our simulator.

Patents are primary sources for what their authors (DRAM designers) state.
They are not specifications.

## Third-pass direct answers

- **Mechanism (§9).**
  - Circuit: an ACT raises a row's wordlines and fires all 8,192 sense
    amplifiers of the page.
  - Rails: VPP for the wordline, via an on-die pump/generator behind DDR4's
    2.5 V pin; the regulated array supply for sensing and restore.
  - Failure: generators and reservoirs are sized for a bounded rate. Faster
    activation droops VPP (weak access, incomplete restore) and the array
    supply (slow or failed sensing).
  - Timing parameter: tRRD/tFAW expose that bound. Gillingham US9236095:
    "the tFAW restriction limits the current drive requirements on the
    internal Vpp generator". tFAW scales with page size, i.e. with bitlines
    per ACT.
  - Datasheet cross-check [D]: about 647 pC VDD and 62 pC VPP per ACT
    (from IDD7), versus 156–708 pC first-principles sensing charge.
- **PRADA (§10).** Its premise is unsupported for 2D DDR4.
  - The data path draws no VPP and is not what tFAW scales with.
  - Every PuD primitive draws 1–5 VPP and 1.2–2.2 array ACT-equivalents
    (`x k`).
  - Supportable part: total chip power per ACT is lower without column/I/O
    current. In 3D stacks, column current can bind IR drop first.
  - Settle it by measuring the external DDR4 VPP pin during multi-Bank PuD
    above the tFAW rate.
- **HBM (§11).**
  - Rails VDDC/VDDQ/VPP.
  - JEDEC defines only IDD0/IDD4R/IDD4W loops (no IDD7 reported).
  - tRRD/tFAW apply per pseudo-channel.
  - Ayna has no VPP, peak or window terms.
  - In 3D, IR drop from column current binds first (Shevgoor). HBM-PIM keeps
    baseline timing.
  - VPP/IPP numbers and the JEDEC text are not public.
- **Recommended constraint (§12).** A per-rail ACT-equivalent token budget,
  prototyped as an opt-in. Under the VPP rail (reference):
  - BLP: −72% (71.5 vs 252).
  - SALP: −75% (71.6 vs 281).

  Under the array rail:
  - BLP: −51% (124).
  - SALP: −55% (125).

## 9. Why DRAM limits the activation rate: the mechanism

### 9.1 The causal chain

1. **Circuit.** An ACTIVATE does two things.
   - It drives one row's wordlines to a boosted level (VPP). The structure is
     hierarchical: master wordline, then driver, then sub-wordlines in each
     mat.
   - It fires every sense amplifier of that row. That is 8,192 for a DDR4 x8
     1 KB page [S Micron datasheet, page size].
2. **Rail.** The two halves draw from different supplies.
   - The wordline charge comes from the **VPP** supply. On DDR4 this is an
     external 2.5 V pin feeding on-die circuits. On DDR3 and earlier it was
     an on-die charge pump fed from VDD.
   - The sensing/restore charge comes from the **array supply** (Vbl/VCORE),
     regulated from VDD.
   - Both sources have finite current, a finite on-die reservoir and
     response time, and sit behind pads, package and on-chip grid resistance.
3. **Failure.** Too many activations in a short time cause droop.
   - VPP droop gives a weaker access transistor: slower activation and
     incomplete restore of the cell.
   - Array-supply droop gives slower, less sensitive sensing and incomplete
     restore/precharge within the timing. Errors follow.
4. **Timing parameter.**
   - The vendor sizes the generators for a bounded activation rate, and JEDEC
     exposes that bound as **tRRD** (spacing) and **tFAW** (at most 4 per
     rolling window).
   - Refresh can exceed that rate only because the vendor staggers its
     internal activations inside tRFC, within the same power design.

Sources for each link follow.

### 9.2 Evidence per link

**Circuit and rails**
- Vogelsang (MICRO'10, p.4) [S]: "four main voltage domains: wordlines are
  boosted above Vdd (Vpp domain) … Vbl … Vint … regulated from the external
  voltage Vdd; … Vdd … supplies … the charge pumps and generators". Plate and
  well bias draw "very little current".
- Vogelsang p.2 [S]: "The center stripe contains … voltage regulators and
  pumps of the power system".
- Ha (Stanford PhD 2018, printed p.42) [S]: VCORE supplies the bitline sense
  amplifiers and VPP the wordlines.
- Ha printed p.48 [S]: "IDD4 is a column operation and there should be no
  additional power consumed on the VPP power supply other than the wordline
  leakage."
- SiMRA (DSN'24, p.3 fn.1) [S]: VPP is "used exclusively to assert a
  wordline during a DRAM row activation".
- JESD79-4 p.6 [S]: VPP is the "DRAM Activating Power Supply".

**Finite capacity**
- VPP pump efficiency is low.
  - Etron US7277315B2 [S]: efficiency = (2·VDD − VPP)/VPP; examples "40%",
    "25%".
  - Nanya US7764569B2 [S]: a worked example at "30%".
  - Ha App. B [S]: "EFF= 33.3% # trippler charge pump".
- Why DDR4 moved VPP off-chip.
  - Intel US9355688B2 [S]: DDR4 "addresses decreasing charge pump
    inefficiency by setting a somewhat higher input voltage … standardized
    2.5 V … even with the input voltage standardized at 2.5 V, the charge
    pumps are inefficient". So an on-die pump still sits behind the 2.5 V pin.
  - Teledyne LeCroy "Tuning DDR4" slide 15 [S]: "Separate Vpp voltage rail
    … Reduces voltage draw & die space".
- Reservoir and droop. Proebsting, US6373753B1 [S] (1990s device; 4.0 V
  VPP):
  - "the capacitance of the VPP node to VSS may be about 400 pF";
  - "The charge removed from VPP … may be about 20 pC … one active memory
    cycle will reduce the VPP voltage by about 50 mV";
  - "VPP may still 'wander' in voltage slightly depending on the frequency
    and interval between various cycles".
- Pump response. Nanya US20090257272A1 [S]: "a response time between the
  detector and the charge pump will be significant".
- Array regulator. Keeth/Bunker (Micron) US6710630B2 [S]:
  - "the voltage regulator's stability can in large part be dependant upon
    the amount of decoupling capacitance available";
  - the VPP pump load roughly doubles when twice the rows fire: "6.5
    milliamps … in an 8 K refresh mode … over 12.8 milliamps … in a 4 K
    refresh mode".

**Failure modes**
- Sensing current.
  - Mitsubishi US4916671A [S]: "Since all sense amplifiers … are activated at
    the same time, a current … shows a peak value … this drop of the supply
    voltage causes the sensitivity of the sense amplifier to deteriorate."
  - Rambus US20040062120A1 [S]: "current spikes can reduce the internal
    supply voltage and cause failure in circuits on the same die … With
    multiple banks simultaneously doing a row sense, the current spike effect
    can be additive".
- Low VPP. Yaglikci et al. (DSN'22) [S]:
  - "a lower VPP creates a weaker channel in the access transistor";
  - tRCDmin rises from 11.6 to 13.6 ns as VPP falls from 2.5 to 1.7 V;
  - the cell voltage saturates 4.1 / 11.0 / 18.1% lower at VPP 1.9 / 1.8 /
    1.7 V;
  - tRAS exceeds nominal below 2.0 V.
- Low array voltage. Voltron (SIGMETRICS'17, p.7) [S]: "As Varray decreases,
  the sense amplifier needs more time to latch in the data … restoration
  latency (tRAS) and the precharge latency (tRP) increase". Below Vmin, errors
  occur because operations "cannot fully complete within the time interval
  specified".

**Timing parameters**
- Gillingham (Mosaid/Conversant), US9236095B2, LPDDR2 context [S]. This is
  the most explicit statement: "the tFAW restriction limits the current drive
  requirements on the internal Vpp generator, and perhaps other internal
  voltage generators as well, by forcing the user to activate a maximum of
  four banks in the rolling tFAW window. This restriction allows a size of
  the Vpp generator to be reduced from that required for unrestricted bank
  activation, thereby saving die area and cost."
- Shevgoor (MICRO'13, p.6) [S]: in 2D DRAM "charge pump violations typically
  happen before IR-drop violations … timing constraints (tFAW, tRRD) in 2D
  DRAM chips refer to the rate at which Activates can be performed". Pumps
  handle "at most 4 simultaneous activates".
- Newton §III-D [S]: reducing tFAW needs a stronger LDO and pump driver, at
  higher die area.
- D. Wang (UMD PhD 2005, printed p.69) [S]: tRRD and tFAW each "Limits peak
  current profile". Printed p.104 adds a thermal purpose: to "avoid the
  addition of heat removal mechanisms".
- Chang et al. (HPCA'14 §4.3.3) [S]: "Because an ACTIVATE draws a lot of
  current, DRAM standards define two timing parameters … so that ACTIVATEs do
  not over-stress the power delivery network".
- Not every author attributes tRRD to power alone. Vogelsang p.2 [S]
  attributes part of tRRD to command/address decode.
- JESD79-4 and the Micron datasheet give no rationale [S].

### 9.3 Charge per ACT: first principles vs the datasheet (8Gb x8 DDR4-2400 Rev H)

- **Array (sensing) charge [D].** Each of the 8,192 sense amplifiers pulls
  one bitline from VBLP (half the array voltage) up to the array voltage:
  `Q_array ≈ 8192 · C_BL · V_array/2`.
  - Ha's LPDDR4 numbers (C_BL 40 fF, VCORE 0.95 V [S, App. B]): 156 pC.
  - Voltron/Vogelsang 55 nm (C_BL 144 fF [S, p.23]; 1.2 V [U for DDR4]):
    708 pC.
  - Cell restore adds `C_cell/C_BL` ≈ 0.17–0.25 of that (10/40 fF Ha;
    24/144 fF Voltron; PRADA's C_BL = 4·C_C).
- **VPP (wordline) charge [D].**
  - Per-mat wordline capacitance (Ha [S]): SWL 0.03 + FX 0.06 + MWL 0.08 pF
    = 0.17 pF.
  - 8,192 bits / 512 bitlines per mat = 16 mats, so 2.7 pF.
  - Times a wordline level of 2.5–3.0 V, that is 6.8–8.2 pC at the
    wordline.
  - Through an internal pump of 33–50% efficiency [S above], 14–25 pC drawn
    from the VPP pin.
  - Proebsting's older device: 20 pC per cycle [S].
- **Datasheet, VDD [D].**
  - From IDD0: `E/VDD = 0.568 nJ / 1.2 V = 473 pC` per ACT+PRE above
    standby.
  - From IDD7 (at nFAW 26 > 4·nRRD the pattern runs at 4 ACT per tFAW,
    with one RDA, i.e. BL8 = 4 CK, per ACT): read duty = 4·4/26 = 0.615 of
    the IDD4R stream. ACT current = IDD7 − IDD3N − 0.615·(IDD4R − IDD3N)
    = 228 − 47 − 61.5 = 119.5 mA. Per ACT: 119.5 mA · 21.66/4 ns =
    **647 pC**.
  - The first-principles array charge (156–708 pC) brackets both. The
    sensing charge is the bulk of the ACT's VDD charge, through the array
    regulator.
- **Datasheet, VPP [D].**
  - From IDD7: (IPP7 − IPP3N) · 5.415 ns = (16 − 4.5) mA · 5.415 ns =
    **62 pC per ACT** (0.16 nJ at 2.5 V).
  - From IDD0 the difference IPP0 − IPP3N = 3 − 4.5 mA is negative. This is
    an artefact of datasheet maxima, and the reason the plugin clamps the
    VPP term to 0.
  - 62 pC vs 14–25 pC first-principles: same order. The datasheet maximum
    also includes decoders, pump overhead and margins.
- **Which rail binds 4 ACT/tFAW.**
  - The sources name the VPP generator explicitly (Gillingham, for tFAW;
    Shevgoor, for 2D).
  - They name sensing current for supply droop and refresh staggering
    (Mitsubishi, Rambus, Mukundan, Ha).
  - No source ranks the two for DDR4 [U]. Both scale with the number of
    bitlines activated (§9.4).
- **Averages vs instants.**
  - All IDD/IPP values are "time-averaged currents" (Micron p.312) [S].
  - VAMPIRE p.7 [S]: current-measuring equipment reads averages "every
    hundreds of microseconds … whereas DRAM commands take on the order of
    tens of nanoseconds".
  - The short-term limit is encoded only by tRRD/tFAW.
  - Illustration with Proebsting's numbers [D, cross-era]: 50 mV per ACT
    without pump recovery. Three back-to-back ACTs exceed DDR4's ±120 mV VPP
    AC-noise allowance (Micron Table 78) [S].

### 9.4 What tRRD_S / tRRD_L / tFAW protect; page size; refresh

- **Page-size dependence** [S Micron Table 161, DDR4-2400]:
  - tFAW = 13 / 21 / 30 ns for ½ / 1 / 2 KB pages;
  - tRRD_S = 3.3 / 3.3 / 5.3 ns.
  - D. Wang printed p.103 [S]: ACT current "depends on the number of bits in
    a row that are activated in parallel".
  - Wang printed p.105 [S]: "with the larger row size, each row activation
    on the … x16 configuration draws more current … the data sheet requires
    that the row activations must be spaced farther apart".
  - So tFAW scales with bitlines (and wordline length) per ACT. That is the
    sensing and wordline charge, not the data path: the data path is
    32/64 bits per burst whatever the page size.
- **tRRD_S vs tRRD_L.**
  - No power source distinguishes them [U].
  - Bank groups exist for column interleaving (Mukundan p.2) [S].
  - Vogelsang attributes tRRD partly to command decode [S].
- **Refresh.**
  - Mukundan (IBM, ISCA'13 §4) [S]: "Activating a large number of pages
    simultaneously generates more sensing current than the internal regulator
    or the power delivery network can sustain. Therefore, refresh pages are
    internally divided into subgroups … 256 pages … into 32 subgroups …
    staggered every 10 ns", with `tRFC = (N−1)·tSTAG + tRC_refresh`.
  - Hynix US7263021B2 [S]: "piled refresh … bank 0 to bank 3 are firstly
    activated and, then, bank 4 to bank 7 … after … tRRD".
  - Ha printed p.81 [S]: tRFC "is set to avoid instantaneous drop in power
    supply voltage, especially VDD".
  - Bhati [S]: auto-refresh exceeds tFAW "since … power surge are exactly
    known and optimized for AR".
  - So refresh is not an exception to the power limit. It is vendor-sequenced
    activation sized to the same supplies.
  - Our part refreshes 128 rows per tRFC = 350 ns [D, §1.1].

## 10. PRADA's claim tested against the mechanism

### 10.1 Per-command ACT-equivalents per rail [D]

One conventional ACT+PRE = 1 on each rail. Per subarray (multiply by `k`
for a lockstep `k`-set: each subarray has its own wordline drivers and sense
amplifiers, PAGE §4.1 [S]). Ranges in brackets.

| Command | VPP (wordline charge) | array (sense/restore charge) | VBLP (precharge generator) | basis |
| --- | --- | --- | --- | --- |
| conventional ACT+PRE | 1 | 1 | ≈0 (equalization shorts BL/BLB) | definition |
| `ACT_PUD_OC` (first row of MAJ, before sensing) | 1 | 0.2 [0.14–0.25] (restore of its cell, at the later sense) | 0 | one raised wordline; extra cell on the bitline: `γ/(1+γ)`, `γ = C_C/C_BL` = 0.17–0.25 |
| `ACT_PUD` (extra row: MAJ middle, or RowCopy destination) | 1 | 0.2 [0.14–0.25] | 0 | same |
| `ACT_PUD_S` (raise + sense) | 1 | 1 | 0 | one row sensed |
| `ACT_PUD_S_OC` | 1 | 1 + offset cancellation [U] | 0 | OC energy has no source |
| `N` (separate BL/BLB precharge, charge share, re-sense) | 0 (WL stays high, PRADA Fig. 8 [S]) | ≈1 [0.85–1.0; data-skewed ≤ 1.9] | balanced ≈0; skewed 0.45–1.25 | tools report §9.3 Route B |
| terminal `PREpb` | 0 on VPP; lowering every raised WL loads the negative-WL supply [U for DDR4] | 0 | ≈0 (balanced) | — |

Primitives at `k = 1` (VPP / array):

| Primitive | VPP | array |
| --- | ---: | ---: |
| RowCopy, n destinations | 1+n | 1+0.2n |
| RowCopy, 1 destination | 2 | 1.2 |
| MAJ3 | 3 | 1.4 |
| MAJ5 | 5 | 1.8 |
| NOT | 1 | ≈2.0 |
| NOT_COPY | 2 | ≈2.2 |

- The array column for MAJ (1.4 / 1.8) reproduces Ambit's +22% per raised
  wordline (0.2 per extra cell), from bitline physics.
- A `k`-command multiplies both columns by `k`.
- A DDR4 TRA raises three wordlines in one command; PRADA's sequence raises
  them in successive commands. Either way the VPP charge is three
  wordlines'.

Measured in our trace [M], 16 Banks, `k = 1`:
- Up to 26 `ACT_PUD*` and 16 sensing ACTs in one 26-CK window (§2.2).
- That is **6.5x the VPP budget** of a conventional rank (4 ACT/tFAW).
- On the array rail it is about 4–5x (16 senses plus the 0.2-weighted
  rows).

### 10.2 Is there a reading under which PuD stresses the supplies less?

PRADA's argument: tRRD/tFAW budget the RD/WR data path, so ACTs without
RD/WR are free.

- **What RD/WR draw (8Gb x8 Rev H) [D].**
  - Column/data-path current at full bus rate: `IDD4R − IDD3N = 147 − 47 =
    100 mA` on VDD, plus VDDQ I/O (not in IDD). That is comparable in
    magnitude to the activation current at the tFAW rate (≈ 87–119 mA, §9.3).
  - The VPP difference in IDD4R is zero (IPP0 applies to IDD4R; Ha: no VPP
    load from column operations) [S].
  - **The data path does not draw from the VPP rail at all.** It draws from
    the periphery/global I/O VDD and VDDQ circuits, not from the array supply
    that sensing loads.
- **Supportable parts of PRADA's statement:**
  - A PuD window without RD/WR has no column or I/O current, so the chip's
    *total* VDD+VDDQ power for a given ACT count is lower than in IDD7 or a
    transfer phase. Our model agrees: the PuD-phase peak at 16 Banks is
    2.68 W, below the transfer phase's 4.3 W (§2.1).
  - In 3D stacks, column current can bind IR drop first (Shevgoor §4.4, §11).
- **Not supportable:**
  - That tRRD/tFAW exist because of the data path in 2D DRAM. The design
    sources tie tFAW to the VPP generator and sensing current. tFAW scales
    with page size (bitlines sensed), not with burst width. JEDEC applies it
    to ACT commands whether or not any RD/WR follows.
  - That PuD activations are "free" of it. Every PuD primitive draws 1–5
    VPP ACT-equivalents and 1.2–2.2 array ACT-equivalents (`x k` for a
    `k`-set), on exactly the rails the window protects. Multi-wordline
    operations *raise* the VPP load per primitive.
- **PRADA's only source** ([27], §5) gives no measurement and keeps a reduced
  tRRD (§5.2–5.3).
- **What would settle it.** DDR4's VPP is an external pin, so it can be
  measured.
  - Measure the VPP pin current and voltage transient (shunt +
    oscilloscope) and the error rate under VPP underscaling.
  - Run PuD sequences in 1, 2, 4, 8, 16 Banks with activation rates above 4
    per tFAW, on real chips (DRAM Bender / SoftMC class).
  - Alternatively, a vendor statement of the VPP generator and array
    regulator capacity.

### 10.3 What real-chip PuD studies observed [S]

- **SiMRA** (DSN'24):
  - Activates 2–32 rows simultaneously.
  - VPP underscaling from 2.5 to 2.1 V lowers success by at most 0.41%.
  - 32-row average power is 21.19% below REF, from one module.
  - This is average power, one Bank, no multi-Bank rate above tFAW.
  - VAMPIRE explains why such averages cannot show ns-scale droop.
- **FCDRAM:** no power or supply analysis.
- **ComputeDRAM:** supply sweep 1.2–1.6 V with vendor-dependent effects; no
  power-limit analysis.
- **HiRA:** counts its activations toward tFAW "within the power budget of a
  DRAM rank".
- **pLUTo:** "The achievable degree of subarray-level parallelism is limited
  by the tFAW … This constraint protects against the deterioration of the
  DRAM reference voltage".
- **Summary:** none tested concurrent multi-Bank PuD above the tFAW rate. None
  measured instantaneous current. The question is open on silicon.

## 11. HBM (and GDDR/LPDDR for contrast)

**Rails:**
- HBM2: "three power supply rails, VDDC, VDDQ, and VPP" [S, Ayna arXiv
  2610.14244 §4.1, quoting JESD235D]. VPP is "Pumped supply rail (high
  voltage used for row/wordline activation)".
- HBM2E: VDDC = VDDQ = 1.2 V [S, Samsung Hot Chips 32 poster].
- HBM3: core 1.1 V, I/O 0.4 V signalling [S, Synopsys bulletin].
- HBM3E: VDD 1.067–1.177 V [S via Ayna §6.2].
- Not obtained [U]: VPP and VDDQL values for HBM3; JEDEC JESD235/238 text
  (403); SK hynix HBM3 JSSC (paywalled); Samsung/SK hynix HBM2 datasheets.

**IDD loops:**
- JESD235 specifies "IDD0, IDD4R, and IDD4W current measurement loops" [S
  via Ayna §4.2].
- No IDD7-like bank-interleave loop is reported [U whether one exists].
- Measured HBM2 (36 chips, VDDC+VDDQ only, VPP not measured): IDD0
  309.7 mA per stack at 1200 MT/s.
- A read draws more current "than any other tested operation including
  refresh (by 3.1×)".
- An engineered pattern exceeds the highest JEDEC loop by 23.6% [S, Ayna].

**Activation windows:**
- JESD235A §3.2.1 [S, excerpt]: "Array timings are calculated individually
  for each Pseudo channel".
- Asifuzzaman (ICCAD'21) [S]: tFAW "does not apply to ACT commands
  targeting different pseudo channels".
- This repo's HBM3 preset (`python/ramulator/dram/hbm3.py:246`) has
  nRRDS 4, nRRDL 5, nFAW 24 at tCK 625 ps (2.5 / 3.125 / 15 ns), per
  pseudo-channel. It has no per-value citation.
- `hbm3_pud.py` adds no PuD activation-window edges.
- `docs/pud/references/hbm3-pud-modeling-reference.md:372–376` records them
  as "uncalibrated PuD omissions, not HBM3 exemptions".
- The opt-in `pud_activation_window` seam requires Rank and BankGroup levels,
  so it rejects HBM standards. It is a DDR4 experiment.

**Upstream Ayna** (CMU-SAFARI ramulator2 `upstream/main` c6c7a5d,
`python/ramulator/power/ayna.py:16–37`, `src/ramulator/power/hbm/*`) [S]:
- Per-pseudo-channel HBM2 currents at 1200 MT/s: IDD0 28.5, IDD2N 11.8,
  IDD3N 12.4–14.3, IDD4R 202.8, IDD4W 137.4, IDD5B 66.3 mA.
- HBM3 uses HBM3E-extrapolated values.
- **No VPP/IPP, no peak or window, no stack-level limit, no thermal term.**

**3D-stack binding constraint** (Shevgoor MICRO'13; HMC-like, DDR3
parameters) [S]:
- "IR-drop is much more severe in 3D stacks and IR-drop violations are
  encountered before charge pump depletions … Column Rd/Wr instantaneous
  current (IDD4R/IDD4W) is 3x the instantaneous current for Activates (IDD0).
  As a result, the focus must shift from Activates to Column Rd/Wr."
- IR drop worsens up the stack and away from the central TSV strip.
- Their rules count "2 Activates … [as] one Column Read".
- Ayna p.10 attributes edge-bank read variation to TSV-stripe IR drop.
- SK hynix ISSCC'20 abstract cites "3D-accumulation of IR drop" [S].
- Consequence for PuD in HBM [D]:
  - The data-path part of PRADA's argument has more weight in HBM than in
    2D DDR4, because column current binds the PDN.
  - Activations still load per-die pumps ("4 simultaneous activates" per
    die) and count in the same IR budget (2 ACT ≈ 1 RD).
  - PuD removes RD/WR but multiplies ACTs. Whether the net is lower is
    unknown without HBM VPP/IR data [U].
- Thermal: Micron HBM3E TOPER up to 105 °C [S]; refresh doubling above
  85 °C only from snippets [U].

**HBM-PIM:**
- "Maintain the same … timing parameters as baseline" (Hot Chips 33
  slide 8) [S].
- All-Bank mode works "by one command (i.e., ACT, WR, RD, PRE)" (ISCA'23
  tutorial p.11) [S].
- PIM sits on the bottom four dies (TechInsights, secondary) [S]. These are
  Shevgoor's IR-favourable dies; that link is my observation.
- "+5.4% power" [S].
- How all-Bank ACT is reconciled with tFAW is in closed papers [U].

**Contrast:**
- GDDR6 (Samsung K4Z80325BC datasheet §7.6) [S]: activates are limited "in
  a rolling window to ensure that the instantaneous current supplying
  capability of the devices is not exceeded … No more than 4 banks may be
  activated in a rolling tFAW window". This is the clearest vendor wording
  found, and it is an activation-current rationale.
  - The same datasheet: tFAW max(16 ns, 8 tCK); IDD7 1390–1679 mA vs IDD0
    404–452 mA; IPP7 27–35 vs IPP0 14–15 mA.
- GDDR7 activation window: no public text [U]. The repo has no nFAW and
  says so (`gddr7-pud-modeling-reference.md:649`).
- LPDDR5 tFAW 20 ns: repo citation only [U].

## 12. What should constrain PuD in the simulator

Candidate models, simplest to most physical. Limits are given for BLP
(Banks at `k = 1`; unconstrained 16 Banks = 252 subarray-prim/µs) and SALP
(`k` at 1 Bank; unconstrained `k = 16` = 281) separately [M,
`data/limits-separate.csv`].

| Model | Basis | BLP limit (throughput, loss) | SALP limit (throughput, loss) | Defensibility |
| --- | --- | --- | --- | --- |
| (i) none (PRADA) | [27]'s uncited assertion | 16 Banks: 252 (0%) | `k = 16`: 281 (0%) | contradicted by §9–10 |
| (ii-a) count: 1 per sensing ACT | JEDEC on sensing only | 183 (−27%) | 281 (0%) | ignores extra wordlines and `k` |
| (ii-b) count: sensing ACT = `k` | as above, per subarray | 183 (−27%) | 182 (−35%) | ignores extra wordlines |
| (ii-c) count: every `ACT_PUD*` once | JEDEC per wordline | 71.5 (−72%) | 281 (0%) | ignores `k` |
| (ii-d) count: every `ACT_PUD*` x `k` | JEDEC per wordline per subarray | 71.5 (−72%) | 71.6 (−75%) | = VPP token |
| **(iii) VPP-rail token** (`token-vpp`: weights 1,1,1,1,0,0 x `k`) | Gillingham / Shevgoor: tFAW sizes the VPP generator; 1 wordline = 1 ACT-eq (§10.1) | **71.5 (−72%)** | **71.6 (−75%)** | most direct source; per-wordline equivalence Derived |
| **(iii) array-rail token** (`token-array`: 0.2,0.2,1,1,1,0 x `k`) | sensing-current sources; §10.1 weights | **124 (−51%)** | **125 (−55%)** | Derived weights; no source ranks rails |
| (iii) array token, primary `k` scaling (`token-array-primary`) | as above with the 0.496 sharing | 124 (−51%) | 200 (−29%) | relies on the §8 misapplication |
| (iv-a) tFAW envelope, report only | datasheet averages | 4 Banks: 70.3 (−72%) | `k ≤ 4`: 70.3 (−75%) | envelope, not a limit |
| (iv-b) IDD7 envelope, report only, primary rule | datasheet averages | 8 Banks: 140 (−45%) | `k ≤ 16`: 281 (0%) | envelope, not a limit |
| (iv-b) IDD7 envelope, report only, linear rule | datasheet averages | 8 Banks: 140 (−45%) | `k ≤ 8`: 140.6 (−50%) | envelope, not a limit |

How the token budget is calibrated:
- The conventional worst case (4 ACT+PRE per tFAW, also the IDD7 rate)
  exactly fills 4 tokens per rail.
- A PuD command spends its ACT-equivalents.
- Physical scaling is `x k`.
- Under both rails the budget, not the degree, binds: BLP and SALP saturate
  at the same subarray-activation rate.
- Mixed operating points, stated separately: the best grid point equals the
  SALP figure (VPP 71.6 at 1x16; array 125 at 1x16).

Prototype (opt-in, defaults byte-identical) [M]:
- `pud_activation_window = token | token_primary` with
  `pud_activation_weights` (six ACT-equivalents: `ACT_PUD, ACT_PUD_OC,
  ACT_PUD_S, ACT_PUD_S_OC, N, terminal PRE`).
- It uses the same four-per-nFAW ledger as conventional ACTs.
- No nRRD is applied to PuD commands in token modes.
- Tests: `tests/unit_tests/test_pud_activation_window.py`, 17 tests.
- Re-simulated e2e traces (`k` = 1, 4, 16) are byte-identical. All
  count-mode grid rows are unchanged by the refactor.

**Recommendation (not a decision; default unchanged):**
- Evaluate PuD under **(iii) with both rails**:
  - VPP token as the reference constraint, since it has the most direct
    source;
  - array token as the less restrictive bound.
- Report (i) as PRADA's assumption, i.e. an upper bound requiring vendor
  validation.
- Keep (iv) as context.
- Under the reference constraint, PuD is capped at **4 raised wordlines per
  21.66 ns per rank**, whether the wordlines come from Banks or from `k`:
  - BLP: −72% vs 16 free Banks.
  - SALP: −75% vs `k = 16`.
  - The F16 `k` gains and the PuD-faster GEMV result do not survive this
    cap (§2.5, §7.4).

Suggested paper wording:

> "Commodity DRAM sizes its wordline (VPP) generator and array supply for at
> most four row activations per tFAW window; tFAW scales with page size and
> exists independently of column accesses (refs: Gillingham US9236095,
> Shevgoor MICRO'13, Wang 2005, Micron DDR4 datasheet). PuD operations draw
> from the same supplies: each primitive raises 1–5 wordlines and senses
> 1–2 times per subarray, k times for a k-subarray command. PRADA's
> exemption rests on an unmeasured assertion of its ref. [27], which itself
> keeps tRRD. We therefore charge PuD commands in ACT-equivalents against
> the tFAW budget (VPP-rail model; array-rail model as sensitivity) and
> report the unconstrained case as an upper bound that would require vendor
> validation of the VPP generator and array regulator."


---

# Fourth pass (2026-11-26): exhaustive survey of how PuD papers treat activation power

Purpose: test the third pass's reference model (§12: "every raised wordline
counts as one ACT against 4 per tFAW") against everything the PuD /
in-DRAM-computing literature, its code artifacts and the DRAM design
literature say. It is done independently and does not assume §1–§12.

Labels (as in the third pass):
- **[S]** primary source quote (document, page or section). Page numbers
  are PDF pages unless "printed" is given.
- **[C]** code: repository, commit, file:line.
- **[D]** derived here; the arithmetic is shown.
- **[U]** unknown or not obtained.

Method:
- Every paper was read as PDF text (PyMuPDF), NFKC-normalised. Without
  normalisation, math-italic "𝑡𝐹𝐴𝑊" in Proteus and the Oliveira thesis is
  missed.
- Each paper was searched for: tFAW/FAW/"four activation", tRRD/RRD, power,
  peak, current, charge pump/pump, VPP, wordline driver, IR drop, thermal,
  budget, bank(-level) parallel, subarray, simultaneous, CACTI/SPICE/
  DRAMPower. "Not stated" below means none of these produced a relevant hit
  outside the reference list.
- Code artifacts were cloned and read, not built or run.
- Quotes re-checked by hand in this pass are marked ✓: ELP2IM, Chatterjee,
  Proebsting, SiMRA Fig. 5, MIMDRAM `dram_ctrl.cc`, upstream
  `ddr4_pum.py`, PipeDRAM `sks_integration.py`.

## Fourth-pass direct answers

- **Taxonomy (§14).** 43 PuD / in-DRAM-compute works were classified
  (plus 5 single-operation characterisation works, theses and surveys):
  - (i) 31 are silent on any activation-rate or power limit while
    reporting multi-bank or multi-subarray parallelism, or report
    single-op characterisation only;
  - (ii) 4 acknowledge the limit and exempt it or assume it away (PRADA,
    pLUTo, Proteus, Sieve);
  - (iii) 7 apply tFAW/tRRD or another activation limit (Buddy TR /
    Seshadri thesis, ELP2IM, Count2Multiply, HiRA, PULSAR, CODIC, PUDTune);
    MIMDRAM's gem5 code also does, although its paper is silent;
  - (iv) 2 impose an explicit power budget (ELP2IM, ARTEMIS);
  - (v) 1 measures power on silicon (SiMRA; average, one module, rail and
    method not stated).

  The bins overlap: ELP2IM is in (iii) and (iv), SiMRA in (i) and (v).
- **No paper counts every raised wordline as one ACT.** The strictest
  published practice charges one ACT, or one tFAW slot, per *command or
  operation*:
  - MIMDRAM's gem5: one slot per AAP [C];
  - HiRA: per activation;
  - Count2Multiply: per AAP;
  - ELP2IM: halves banks per window, rule unstated.

  The §12 reference model is therefore **more pessimistic than anything
  published**. It is not supported as an equivalence:
  - Proebsting ✓: about 80% of an ACT's VPP charge goes to select lines,
    not the wordline.
  - DDR4/DDR5 externalised VPP but kept a page-size-dependent tFAW.
  - Fine-grained-activation papers budget tFAW per amount of array
    activated (Chatterjee ✓, FGDRAM, Sectored DRAM).
  - SiMRA ✓: 32 simultaneously raised rows in one subarray cost +9% module
    average power over ACT+PRE.

  It is a defensible **pessimistic bound**, not the reference (§16).
- **Which rail binds on DDR4: not established by any source.**
  - VPP-generator statements are mostly pre-DDR4 or LPDDR (Gillingham,
    Samsung 1995, Hynix 2009, Shevgoor's DDR3 reasoning).
  - DDR4-era statements name sensing current through the array regulator
    (Mukundan, IBM, DDR4), or both the LDO and the pump (Newton, SK hynix).
  - Both IDD and IPP scale with page size.
- **Recommended reference instead (§16):** per-subarray activation-event
  accounting, close to the third pass's array token.
  - One ACT-equivalent per subarray sensing event, plus a fractional
    weight (about 0.2–0.3) per extra row raised in an already-selected
    subarray, `x k` across subarrays.
  - Keep tRRD-like spacing between events.
  - The per-wordline VPP token is the pessimistic bound; unconstrained is
    the optimistic bound (the field's majority).
  - A refresh-rate envelope (about 2x the tFAW row rate) is a datasheet-
    backed intermediate.
- **Code artifacts (§15):**
  - Only MIMDRAM's gem5 applies tRRD/tFAW to PuD commands, one slot per
    AAP. Its multi-bank runs are simulated.
  - Proteus, pLUTo, PipeDRAM and the DRISA-style models multiply or divide
    by #subarrays × #banks analytically.
  - Proteus and pLUTo have only toy tFAW variants.
  - PipeDRAM implements tFAW but turns it off.
  - Upstream Ramulator 2 `DDR4_PUM` exempts PuD commands from
    nRRDS/nRRDL/nFAW explicitly, as does EasyDRAM's ROWC.
- **Unknown:** no paper or patent measures or simulates the instantaneous
  supply current of multi-wordline activation, or of multi-bank /
  multi-subarray activation above the tFAW rate (§17).

## 13. Per-paper extraction

Columns follow the brief:
- **Par.**: parallelism evaluated;
- **tRRD/tFAW**;
- **Power**: treatment;
- **Multi-row supply cost**: circuit statements;
- **Si**: real-silicon evidence;
- **Code**: artifact.

"—" means not stated (searched as in the Method).

### 13.1 Ambit / RowClone lineage and SAFARI frameworks

| Paper (version read) | Par. | tRRD/tFAW | Power | Multi-row supply cost | Si | Code |
| --- | --- | --- | --- | --- | --- | --- |
| RowClone, MICRO'13 (omutlu/pub PDF) | FPM in-subarray; PSM between banks; 8 banks/rank simulated. p5: "not possible in today's DRAM chips to activate multiple subarrays within the same bank simultaneously" | — | energy only, Rambus + Micron models (p8) | FPM changes "the input to the subarray row decoder from src to dst" (p4); no supply text | — | — |
| Buddy-RAM TR, arXiv 1611.09988v1 | "1, 2, and 4 DRAM banks" (p9) | **applies**: "the controller 1) adheres to power constraints like tFAW" (p8 §5); "Even with power constraints like tFAW, Buddy with two or four banks can achieve close to an order of magnitude higher throughput" (p9) | +22%/extra wordline: "Based on our analysis" (p9) | — | — | — |
| Seshadri PhD thesis, arXiv 1605.06483v1 (origin of 22%) | 1–4 banks; "26.8X better throughput with 4 banks" (p104) | **applies (stated)**: "adheres to power constraints like tFAW which limit the number of full row activations during a given time window" (p100) | "Rambus model … we increase the energy of the activate operation by 22% for each additional wordline raised … triple-row activation will consume 44% more energy" (p104). No derivation, rail or component | — | — | — |
| Ambit, MICRO'17 (omutlu/pub PDF) and arXiv 1905.09822v3 | "regular DRAM module with 8 banks" (p10); Ambit-3D 256 banks; "scales linearly with … number of banks or subarrays" (p2) | **silent**: 0 hits; the TR/thesis tFAW sentence is dropped; 1905.09822 Table 1 lists tRAS/tRCD/tRP/tWR only | Rambus power model; "Based on our analysis, the activation energy increases by 22% for each additional wordline raised" (p10). Energy only | split decoder: "complexity of simultaneously raising three wordlines is restricted to the small B-group decoder" (p8 §5.3); no driver/pump/VPP text | — | — |
| SIMDRAM, ASPLOS'21 (local arXiv 2105.12839v2) | 1/4/16 banks (p12); "banks … can operate in parallel, just like conventional banks"; fn 7 "Ambit's throughput scales proportionally to bank count" | silent; only "one-per-cycle" command issue | "CACTI … each additional simultaneous row activation increases energy consumption by 22%" citing Ambit; "both SIMDRAM's throughput and power consumption increase proportionally to the number of banks" (p12) | — | — | (gem5 lives in the MIMDRAM repo) |
| MIMDRAM, HPCA'24 (local 2402.19080v2) | mats concurrently; sensitivity "1–64 [subarrays] per bank … 1–16 per rank" (p14) | paper silent; **code enforces per AAP** (§15) | CACTI + 22% (p11) | — | — | CMU-SAFARI/MIMDRAM |
| Proteus, arXiv 2501.17466v2 | "64 subarrays in only one DRAM bank" (p12); fn 9 C/A bus allows "up to 84 DRAM subarrays" | **acknowledged, assumed non-binding**: "SALP is limited by the tFAW … protects against the deterioration of the DRAM reference voltage … DRAM manufacturers have been able to relax tFAW substantially … [Micron/Broadcom press release 2013] … targeted reduction … for PIM [HBM-PIM, Newton] … tFAW likely does not limit Proteus' scalability" (§5.5 p11) | CACTI 7 + 22% (p11); Perf/W | — | — | CMU-SAFARI/Proteus |
| pLUTo, MICRO'22 (arXiv 2104.07699v6) | 16-subarray default; sweep 1–2048 (DDR4) | **acknowledged; headline tFAW = 0**: Table 3 "unthrottled rate of row activations (tFAW = 0s)"; §5.5 same "reference voltage" text; §8.7 "limits the activation rate … to meet power and reliability constraints"; sweep 0–100% of 13.328 ns gives "approximately 20% for tFAW = 100%"; "more powerful charge pumps could further relax power constraints" (p15) | CACTI 7 per-command energy; "does not vary with different degrees of subarray-level parallelism" | — | — | CMU-SAFARI/pLUTo |
| PipeDRAM, MICRO'26 (local arXiv 2609.30998v2) | 32 subarrays, one bank (p10); mats as pipeline stages | own design silent; about Proteus: "constrained by the DRAM power-delivery limits, e.g., tFAW" (p15) | CACTI + 22% (p10) | — | — | CMU-SAFARI/PipeDRAM (tFAW off, §15) |
| DaPPA, arXiv 2310.10168v3 | SIMDRAM cost model; counts not stated | — | none | — | — | CMU-SAFARI/DaPPA |
| NN-PIM edge-to-cloud, IEEE Micro'22 (arXiv 2209.08938v2) | "scales linearly with the number of DRAM banks … all 16 DRAM banks" (p11) | — | — | — | — | — |
| Hajinazar thesis (2109.05881v1); Oliveira thesis (2508.19868v1) | as SIMDRAM; as MIMDRAM/Proteus | silent; Proteus §5.5 verbatim (p163) | CACTI + 22% | — | — | — |
| Surveys: Modern Primer (2012.03112v5); "Data where it makes sense" (1903.03988v1); Memory-centric (2305.20000v2, 2412.19275v1, 2505.00458v2) | — | — | PuM "low additional area and power overheads" (Primer p17); thermal only for 3D PnM | — | 2412.19275 summarises COTS results | — |

### 13.2 Other PuD / in-DRAM compute

| Paper (version read) | Par. | tRRD/tFAW | Power | Multi-row supply cost | Si | Code |
| --- | --- | --- | --- | --- | --- | --- |
| **ELP2IM**, HPCA'20 (NSF PAR 10216636) ✓ | 8 banks; with and without constraint | **applies**: "We first conduct the experiment without power constraint, which means DRAM can activate all 8 banks simultaneously (even it is not realistic)"; under the constraint Ambit throughput "drops up to ∼83%"; ELP2IM "number of activated banks in the same activate window is now decreased to the half, from 8 to 4 … only drops 56%" (p10). TRA "challenges inherent power constraint, e.g. tFAW" (p1). Exact counting rule not stated | H-SPICE + Micron DDR3 power; reports power. "∼22% for each wordline, which can be attributed to the low power efficiency of charge pump" (p9; ELP2IM's attribution, not Ambit's) | oAAP "aggravates the burden on charge pump, which drives the wordlines" (p2); Ambit "limited by the power delivery network and charge pumps, which have limited capacity to simultaneously drive multi-wordline in different banks" (p9); only source cited is Shevgoor | — | — |
| **PRADA**, ICCAD'24 (local) | 16-bank DDR4; concurrent-bank count not stated; TRA "3 WLs are enabled sequentially" (p5); up to 10RA | **explicit exemption** (§5.6 p6; quoted in §1.2): tRRD/tFAW consider "Read and Write commands … data in/out", so PuD activations are "free from these timing constraints" | per-op energy (Fig. 9); model source not stated | — | — | — |
| **PAGE**, DAC'26 (local) | 1–16 mats × 16 banks | not listed (Table 1) | "Mat-level parallelism could increase the current load on DRAM core power supply … activating 1/2/4/8/16 mats can be configured" (§4.1); power model "not disclosed" (p5) | core-supply sentence only | baseline PuD validated on SK hynix DIMMs + DRAM Bender | — |
| DrAcc, DAC'18 (NSF PAR) | "conservative parallelism at the bank level" (p5), number not given; 16× SALP projection | — | "<2.5W"; "Low Power Mode … decreases the number of active pages"; HSPICE + CACTI. No budget | — | — | — |
| LAcc, DAC'19 | "all the active pages in banks" | — | "5.3 W" reported | — | — | — |
| PIM-DRAM, arXiv 2105.03736v3 | "All the banks work in parallel" (p6); quintuple-row activation | — | HSPICE + Rambus; logic power only | — | — | — |
| DRIM (1904.05782v1), ReDRAM (ICCAD'19), GraphiDe (GLSVLSI'19), Max-PIM (DAC'21), FlexiDRAM (ISLPED'22) | 8 banks / 8 banks / peak / "1024 banks" / 16 banks | — | Spectre / CACTI | — | — | — |
| Shared-PIM (2408.15489v2) | DDR3 timing | — | Micron + Rambus power × latency | — | — | — |
| **Sieve**, ISCA'21 (NSF PAR) | "8 concurrently working subarrays" | — | **assumed away**: "not yet feasible, due to power delivery constraints. However, for this experiment, we assume this is not an issue" (p11); DIMM "around 0.37 Watt/GB" (p8) | "6% more energy for each row activation" | — | — |
| **Count2Multiply** (2409.10136v3) | 1–16 banks, DDR5 | **applies**: one AAP every tAAP + tRRD; "For 16 banks … constrained by the four activation window (FAW) … bounded by tFAW … conservative estimates with a tFAW of 14.5 ns"; all-bank activation "incurs higher power consumption" (p10) | GOPS/W | — | — | unofficial fork only |
| MVDRAM (2503.23817v2), Clutch (2606.22812v1), PUD-LLM (2611.02401v1), BROAD (2610.02502v2), Terracotta (2610.06475) | 4 modules / 16 banks "explicitly model … BLP" / bank-MIMD / — / 32 banks | — | CACTI; Clutch "22% … as reported using real DRAM chips in [SiMRA]", a misattribution (SiMRA reports no 22%) | — | MVDRAM, Clutch latency on COTS DDR4 | — |
| **ARTEMIS** (2407.12638v1, HBM, mixed analog) | — | — | "overall power budget … 60W, in alignment with the HBM conventional DRAM power budget [FGDRAM]" (p9) | — | — | — |
| ATRIA (2105.12781v1), AGNI (2302.07746v1), MAC-DO (2207.07862v3) | 8 banks / — / analog | — | "average power consumption of 23.4W" / added-circuit pumps / µW | — | — | AGNI SPICE |
| PUDTune (2505.05266) | "16 bank-parallel PUD under ACT power constraints" (p4), rule unspecified | applies (unspecified) | — | — | DDR4 on DRAM Bender | — |

### 13.3 Real-chip multi-row activation

| Paper (version read) | Activated simultaneously | tRRD/tFAW | Power / current | Supply findings | Code |
| --- | --- | --- | --- | --- | --- |
| ComputeDRAM, MICRO'19 | 3 rows / subarray, DDR3; multi-bank "can enhance … by interleaving" (future) | — | VAMPIRE model, not measured | VDD sweep 1.2–1.6 V: slow first ACT at low voltage, timing-related | — |
| FracDRAM, MICRO'22 (not ISCA) | up to 4 rows | — | — | 1.4 V PUF test only | — |
| QUAC-TRNG, ISCA'21 | 4 rows; "four banks from different bank groups … due to DDR4's short … tRRD_S" (p8), analytic | tRRD_S only; tFAW 0 hits | — | — | — |
| D-RaNGe (HPCA'19); CODIC (ISCA'21, 2106.05632v1) | single-row; Ramulator banks | CODIC: "while meeting the JEDEC timing specifications (e.g., tRCD, tFAW)" (p11); vendors "know the exact internal DRAM internal power restrictions" | DRAMPower | — | — |
| HiRA, MICRO'22 (local) | 2 rows, isolated subarrays, ~6 ns apart; bank 0 | **applies (sim)**: "Each refresh and row activation in a HiRA operation is counted as a row activation with respect to … tFAW … within the power budget of a DRAM rank" (§5.2 p10) | — | — | — |
| **SiMRA**, DSN'24 (local 2405.06081v1) ✓ | 2–32 rows, one subarray; 16 banks tested one at a time | — | **measured average power, one module**; "extended version" for method not found (fn 10). Fig. 5 read off plot [D]: ACT+PRE ≈ 40.8, 2 rows ≈ 42.3, 32 rows ≈ 44.6, REF ≈ 56.6, WR ≈ 46.6 mW. Instrument, rail(s), loop rate: [U] | VPP 2.5 → 2.1 V lowers success "by at most 0.41%" (Obs. 4); "Simultaneous many-row activation power draw likely meets the power budget of DDR4 chips" (Obs. 5). VPP "used exclusively to assert a wordline" (fn 1) | CMU-SAFARI/SiMRA-DRAM (single bank) |
| PULSAR (2312.02880v2, earlier SiMRA) | 16 banks in application evaluation | **applies (asserted)**: "We count PULSAR's row activations … with respect to … tFAW" (App. A p16); multi-row counting rule not stated | — | — | — |
| FCDRAM, HPCA'24 (local) | "up to 48 DRAM rows in two neighboring subarrays" | — | — | limit attributed to SA drive strength ("not all sense amplifiers are strong enough"), not supply | CMU-SAFARI/FCDRAM (single bank) |
| SiMRA-TRNG (2510.20269), SiMRA-PUF, PuDHammer, PuDGhost, DejaVu | TRNG: "APA … in four DRAM banks concurrently", analytic | — | — | PuDGhost: staged activation for interference, not power | SiMRA-TRNG, SiMRA-PUF repos |
| PiDRAM, TACO'22; DRAM Bender, TCAD'23 | serialized POC ops; tester | see §15 | DRAM Bender: datasheet IDD "do not cover the worst-case (i.e., peak)"; equipment "<10 kHz"; DDR4 rail-shunt setup "work-in-progress" (p12–13) | — | §15 |
| VAMPIRE, SIGMETRICS'18; Yağlıkçı DSN'22 | single-row loops | — | VAMPIRE: average, all pins, readings "every hundreds of microseconds"; DSN'22: VPP shunt removed, no current measured | DSN'22: VPPmin 1.4–2.4 V across modules; tRCDmin rises as VPP falls | VAMPIRE, RowHammer-reduced-VPP repos |

### 13.4 Substrate and fine-grained-activation papers (activation-power evidence)

| Paper (version) | Statement |
| --- | --- |
| SALP, ISCA'12 (local) | MASA "must still obey timing constraints such as tFAW and tRRD" (§5.3) |
| LISA HPCA'16, FIGARO MICRO'20, NoM CAL'20, CLR-DRAM ISCA'20, GS-DRAM MICRO'15 | silent on tFAW; energy via Micron/DRAMPower. FIGARO: "row decoder hierarchy … cannot simultaneously drive two wordlines" |
| Cooper-Balis & Jacob, IEEE Micro'10 | tFAW/tRRD "limit the current draw within a DRAM device by spreading out bank activations"; activation power assumed ∝ row fraction |
| Udipi, ISCA'10 | "wordlines do not contribute as much to overall DRAM energy"; CACTI split: decoder + wordline + senseamps 1.429 nJ vs bitlines 19.282 nJ |
| **Chatterjee, HPCA'17** ✓ | "each activate places a lower burden (approximately 1/8th the baseline) on the charge pumps that supply the high Vpp voltage to the MWL. Thus in the same tFAW period, the subchannels architecture can perform 32 activate operations while the baseline can only perform 4" (p5), although "the entire MWL has been driven" (p3); tRRD still enforced |
| **FGDRAM, MICRO'17** | "smaller DRAM row size … the tFAW … due to power delivery constraints is effectively eliminated … matches the aggregate activation rate in number of bytes that an HBM2 die can sustain under … tFAW" (p7) |
| **Sectored DRAM**, arXiv 2207.13795v4 | relaxes tFAW to "32 sectors (i.e., the number of sectors in four rows)" (§6.3); "10 activate commands each of which activates one sector … consume 20.34% less power than four activate commands" (Rambus model); but one sector cuts ACT power "by only 12.7% … peripheral circuitry makes up a large proportion" (§7.1). The two figures are not reconciled in the paper |
| Half-DRAM ISCA'14; PRA HPCA'17 | [U] not obtained |

### 13.5 Near-bank PIM and design sources (re-verified key claims)

- **Newton §III-D** [S, re-verified]:
  - "Many concurrent ACT command operations cause severe internal voltage
    drop";
  - "To reduce tFAW, the internal LDO … and the DC-DC pump driver strength
    must be increased".
  - It names **both** the array LDO and the pump.
- **NeuPIMs** (2403.00579 p6) [S]: "usually for 4 banks at a time due to
  the power constraints (i.e., tFAW)".
- **AttAcc** (p6) [S]: an HBM power budget "using the loop pattern of
  all-bank interleave read current (IDD7)". This is an average budget.
- **GradPIM** (2102.07511v1 p5) [S], near-bank: scales tFAW/tRRD so that
  PIM operations "yield the same maximum power" as sequential reads under
  tFAW/tRRD. This is the only *power-equivalence calibration* of the window
  found in the PIM literature.
- **GDDR6-AiM poster** [S]: "ACT4, ACT16". There is no tFAW or power text.
- Re-verified verbatim [S]: Gillingham US9236095B2; Shevgoor MICRO'13 p2,
  p6–7; Mukundan ISCA'13 §4; Bhati TC'16; Chang HPCA'14 §4.3.3; Intel
  US9355688B2; Rambus, Mitsubishi and Micron patents of §9.2.
- **Proebsting US6373753B1** ✓ (full passage): "The capacitance of one word
  line may be about 1.5 pF and the total capacitance of the two selected
  array select lines driven to VPP may be about 7.5 pF. The charge removed
  from VPP to boost the two selected array select lines … and to boost the
  selected word line … may be about 20 pC".
- **New design-side sources:**
  - Hynix KR20110060719A [S, machine translation]: VPP sags when "four
    active commands are applied during tFAW"; the fix is an auxiliary pump
    in that case. A second embodiment covers the BLSA control supply.
  - Samsung DE69626769T2 (1995) [S]: VPP pumps sequenced "so that the
    voltage pump circuit can be secured in every tRRD cycle".
  - AMD US12086418B1 [S]: tFAW "set to limit high row activation power";
    remedies are "very small row sizes" or "increase the number of voltage
    pumps … (VPP)".
  - Burn-in patents, Mitsubishi US5917766A / US6414890B2, KR19990014168A
    [S]: driving many wordlines at once exceeds the boost supply's
    capability. They use an external supply in test mode, or accept slow
    (µs) settling.
- **DDR5** [S, SK hynix 16Gb]:
  - tFAW(1K) = max(32 nCK, …) ≈ 11.4–14.5 ns; tFAW(2K) ≈ 14.3–18.2 ns;
  - VPP is external at 1.8 V;
  - "each REFsb counts as an ACTIVATE command for the four activate window
    timing restriction", although REFsb refreshes the same bank in every
    bank group.
- **LPDDR4** [S]: "REFpb also counts as bank activation for the purposes of
  tFAW".

## 14. Taxonomy with counts

PuD / in-DRAM-compute works only. Substrate, near-bank and
measurement-infrastructure papers are excluded and listed separately below.
Bins overlap where noted.

| Bin | Count | Papers |
| --- | ---: | --- |
| (i) silent on activation-rate/power limits (no limit applied, none discussed) | 31 | RowClone; Ambit MICRO'17 (and 1905.09822); SIMDRAM; MIMDRAM (paper); DaPPA; PipeDRAM (own design); NN-PIM Micro'22; Hajinazar thesis; MVDRAM; Clutch; PUD-LLM; BROAD; Terracotta; PAGE (acknowledges core-supply current qualitatively, applies nothing); DrAcc; LAcc; PIM-DRAM; DRIM; ReDRAM; GraphiDe; Max-PIM; FlexiDRAM; Shared-PIM; ATRIA; MAC-DO; ComputeDRAM; FracDRAM; FCDRAM; SiMRA (DSN text); QUAC-TRNG (tRRD_S only); SiMRA-TRNG |
| (ii) acknowledge, then exempt or assume away | 4 | **PRADA**: explicit exemption, "RD/WR data in/out" argument, unmeasured. **pLUTo**: headline tFAW = 0; tFAW "may not limit … severely" because vendors relaxed it and charge pumps could be stronger; −20% sensitivity. **Proteus**: "tFAW likely does not limit", citing a 2013 press release, HBM-PIM and Newton. **Sieve**: power delivery "we assume this is not an issue" |
| (iii) apply tRRD/tFAW or another activation limit | 7 (+ MIMDRAM code) | Buddy TR / Seshadri thesis (stated, 1–4 banks); **ELP2IM** (8 → 4 banks per window); **Count2Multiply** (tRRD per AAP, tFAW across 16 banks); HiRA; PULSAR; CODIC; PUDTune (unspecified "ACT power constraints"); MIMDRAM gem5 code [C] |
| (iv) explicit power budget | 2 | ELP2IM (power-motivated bank-window rule, SPICE + datasheet power); ARTEMIS (60 W HBM) |
| (v) measure power on silicon | 1 | SiMRA (average, one module; rail and method unstated). None instantaneous |

Not counted (single-operation characterisation, no parallel throughput
claim): SiMRA-PUF, PuDHammer, PuDGhost, DejaVu, D-RaNGe.

Excluded from the counts:
- Substrate: SALP and Chatterjee respect tFAW; Sectored DRAM and FGDRAM
  relax it per amount activated; LISA, FIGARO, NoM, CLR and GS-DRAM are
  silent.
- Near-bank: Newton, NeuPIMs and PipePIM respect tFAW; AttAcc and GradPIM
  use a power budget.

How the strictest published practice counts:
- MIMDRAM's gem5 charges one tXAW slot per AAP (two ACTs) [C].
- HiRA counts each activation.
- Count2Multiply counts each AAP.
- PULSAR and ELP2IM do not say how a multi-row activation is counted.

**No paper, artifact or vendor document counts each extra raised wordline
of a TRA/MAJ/APA as a separate ACT.** Under ELP2IM's constraint, Ambit
loses up to 83% of throughput. That is the published precedent closest to
the third pass's −72/−75%.

The 22% genealogy:
- The Seshadri thesis states it as an assumption with the Rambus model
  ("we increase … by 22%").
- Ambit MICRO'17: "Based on our analysis".
- SIMDRAM, MIMDRAM, Proteus and PipeDRAM cite Ambit.
- ELP2IM attributes it to "low power efficiency of charge pump"; that is
  ELP2IM's interpretation.
- Clutch attributes it to SiMRA silicon, wrongly.

It is an energy multiplier with no stated rail. No paper uses it as a
current or peak constraint.

## 15. What the code artifacts do [C]

| Artifact (commit) | PuD latency | tRRD/tFAW on PuD | Multi-bank / subarray throughput |
| --- | --- | --- | --- |
| **MIMDRAM gem5** (CMU-SAFARI/MIMDRAM 23495f1) ✓ | `aapBank`: tRAS + tWLOV, then tRP | **enforced, one slot per AAP**: `gem5/src/mem/dram_ctrl.cc` L1105 "// enforce tRRD" (all banks), L1117 "// enforce tXAW" pushes one `act_tick` per AAP; DDR4 `tXAW = '50ns'`, `activation_limit = 4` (`DRAMCtrl.py` L566-567) | simulated across `BANK_COUNT 16 × RANK_COUNT 2` (`microworkloads/mimdram.h` L11-20). The scheduler appears to serialise row ops (L1213 `nextReqTime`, inference). `aapBank` sends no ACT to DRAMPower |
| Proteus (30abc72) | AAP count × 49 ns (`bbop_manager.h` L34-38) | `tfaw_enabled` caps concurrency at 4 subarrays (1 for ≥ 4-bit) (`bbop_manager.c` L167-194, L443-466); no time value | analytic: `parallel_elements = SUBARRAYS * SIMD_WIDTH` (L203-206) |
| pLUTo (74c2e3a) | units of tACT (`memory_models.py` L116-146) | analytic penalty `tXAW * (q // activation_limit)` (`pluto_sim.py` L88-90), with q already divided by parallelism, so it does not scale with parallelism; tXAW = 13.328 ns | `num_AP*num_rows/parallelism` (L146) |
| PipeDRAM (3844b6b) ✓ | t_AAP = 46.16 ns (`config.py` L36-41) | SKS sub-simulator has a rolling tFAW with AAP = 2 ACTs (`sks_simulator.py` L137-143, L667-744), but **disabled**: `sks_integration.py` L50 `t_faw = 0.0, # tFAW not modeled in PUD framework`, L67 `tfaw_enabled = False` | analytic `/ num_subarrays / NUM_PARALLEL_BANKS` (`bbop_manager.c` L990-993) |
| PiDRAM FPGA (9a48d2a) | hard-placed ACT-PRE-ACT | tRRD gates normal and D-RaNGe ACTs (`command_timer.sv` L166); RowClone's second ACT is issued without the `valid` check (`apa_scheduler.v` L87-103); **no FAW anywhere** | ops serialised by handshake |
| DRAM Bender (ee802e6) | user program | none; tRRD only as constants in a case study | — |
| SiMRA-DRAM, FCDRAM | APA with t1/t2 in FPGA cycles | none | `NUM_BANKS 1`; banks tested sequentially |
| **Upstream Ramulator 2 `DDR4_PUM`** (CMU-SAFARI/ramulator2 7bead6c) ✓ | AAP = `nRAS + nRP + (nRP+3)//4` | **explicitly exempt**: `python/ramulator/dram/ddr4_pum.py` L24 "not subject to nRRDS, nRRDL or nFAW", L116 `_ACTIVATION_RATE_LIMITS = {"nRRDS","nRRDL","nFAW"}`, L123; a test asserts the gap is 1 | simulated; banks back-to-back, subarrays `nCCDM` apart |
| EasyDRAM `DDR5-VRR` (ca6c74e) | ROWC = 3 + nRC | nRRDS/nFAW are ACT→ACT only (L609-610), so ROWC is exempt | simulated |
| PIM_ACC_SIM (DRISA-style, 462d3f7) | `(mul+add)*tRC` per wave | none | analytic |
| Not found | SIMDRAM standalone repo (404), HiRA, official Count2Multiply, any Ambit/RowClone gem5 other than MIMDRAM's, PRADA/ELP2IM/DRISA code | | |

Reading:
- The only PuD simulator that charges the activation window does so
  per *AAP*, more leniently than per ACT.
- The headline numbers of SIMDRAM, Proteus, pLUTo and PipeDRAM come from
  analytic multiplication by subarrays × banks.
- Upstream Ramulator 2 encodes PRADA's exemption.

## 16. Is "every raised wordline = one ACT" the most pessimistic model, and is it right?

### 16.1 Reasons it is too pessimistic

1. **The VPP charge of an extra wordline is likely well below one ACT's.**
   - Proebsting ✓: per cycle, the two array select lines (7.5 pF) are 5x
     the wordline's capacitance (1.5 pF). [D] With the select lines
     swinging VDD→VPP (≈1.9 V) and the wordline VSS→VPP (4 V), the wordline
     is about 6 of about 20 pC, i.e. ≈0.3 of the ACT's VPP charge.
   - Ha's per-mat split (§9.3) gives the sub-wordline 0.03 of 0.17 pF.
   - An extra row raised in an already-selected subarray (TRA in Ambit's
     B-group, MAJ in PRADA) reuses the selected decoders and select lines,
     whether simultaneous or sequential.
   - [U] For a DDR4 hierarchical wordline, whether MWL/FX are shared
     between the raised rows depends on the row addresses.
2. **Within one subarray, multi-row activation has one sensing event.**
   - The array charge of an extra cell is `γ/(1+γ)` ≈ 0.14–0.25 (§10.1).
   - Sensing current is what Mukundan (IBM, DDR4), Mitsubishi and Rambus
     name as the droop source.
   - Newton (SK hynix, 2020) names both the LDO and the pump.
3. **DDR4/DDR5 moved VPP to an external pin**, from a 2.5 V / 1.8 V rail.
   - The stated reason: Kilmer, JEDEC 2011, "Efficiency of VPP pump"
     [S].
   - Yet tFAW persisted in DDR4 and DDR5 (DDR5 1K: 32 nCK) and still
     scales with page size.
   - The datasheets show page-size scaling on **both** IPP and IDD (DDR5
     x8 vs x16: IPP7 52.8 vs 73.5 mA; IDD7 312 vs 450 mA [S]).
   - So the residual reason for tFAW is not identifiable as VPP alone. The
     pre-DDR4 VPP-pump sources (Gillingham LPDDR2, Samsung 1995, Shevgoor's
     DDR3 reasoning) do not establish VPP as the DDR4 binder.
4. **The fine-grained-activation literature budgets the window per amount
   of array activated, not per command or wordline.**
   - Chatterjee: 32 ACTs per tFAW for 1/8-row activation, even with the
     whole MWL driven.
   - FGDRAM: "aggregate activation rate in number of bytes".
   - Sectored DRAM: "32 sectors … within a tFAW".
   - JEDEC charges one ACT for a DDR5 REFsb that refreshes a bank in every
     bank group.
5. **Silicon.**
   - SiMRA ✓: 32 rows raised simultaneously in one subarray draw ≈ 44.6 mW
     vs ≈ 40.8 mW for ACT+PRE (+9%), below WR and REF (module average).
   - The same experiment works with VPP lowered to 2.1 V (−16%) with
     ≤ 0.41% success loss.
   - [D] If each of the 31 extra wordlines cost one ACT's VPP charge
     (≈62 pC × 2.5 V ≈ 0.16 nJ, §9.3), the op would cost ≈ 5 nJ more. A
     +3.8 mW difference then implies ≤ 0.8 M ops/s, i.e. one op per
     ≥ 1.3 µs.
   - Caveat: the loop rate and the measured rails are not stated. If VPP
     came from the separate bench supply (as in SiMRA's VPP sweeps), VPP
     current was not in the measurement at all.
   - This is **weak** evidence that the extra wordlines are cheap. It is
     **not** evidence about multi-bank bursts.
6. **Refresh demonstrates headroom above the tFAW row rate.**
   - DDR4 8Gb: 128 rows per tRFC 350 ns, i.e. ≈ 7.9 rows per 21.66 ns,
     ≈ 2x the 4/tFAW rate [D, §1.1].
   - DDR5 16Gb: ≈ 2.5x [D, survey].
   - Refresh stays inside the IDD7/IPP7 averages and is vendor-staggered
     (Mukundan, Bhati, Chang). So the supplies can carry about 2x the
     external ACT rate when sequencing is controlled.
7. **Publication practice.**
   - No published model counts per wordline. The strictest artifact
     (MIMDRAM) counts per AAP.
   - A reviewer can cite Proebsting, the DDR4 VPP externalisation, SiMRA
     and the fine-grained-activation papers against a per-wordline charge.

### 16.2 Reasons it may be right, or even optimistic

1. **Extra wordlines do load VPP roughly additively.**
   - Burn-in/stress patents (Mitsubishi US5917766A, US6414890B2,
     KR19990014168A) state that driving many wordlines at once exceeds the
     boost generator's capability. Designers then supply VPP externally or
     accept µs settling, which ns-scale PuD cannot.
   - Chatterjee ties the VPP pump burden to the number of local wordlines
     raised. A full-row extra wordline raises local wordlines in every mat,
     i.e. a full-row LWL load.
2. **Vendor and design statements tie tFAW/tRRD to the VPP generator.**
   - Gillingham;
   - Samsung 1995 (pump per tRRD);
   - Hynix 2009 (VPP sag at 4 ACT/tFAW, auxiliary pump);
   - AMD 2023 ("increase the number of voltage pumps … (VPP)");
   - Shevgoor ("charge pump violations typically happen before IR-drop
     violations" in 2D).
   - Even with an external 2.5 V pin, Intel US9355688B2 says on-die pumps
     remain.
3. **Multi-bank and lockstep cases can exceed what any window model
   captures.**
   - A `k`-subarray or all-bank command fires several sensing events in
     the same instant. tRRD (≥ 3.3 ns) forbids that for ACTs.
   - Rambus: "With multiple banks simultaneously doing a row sense, the
     current spike effect can be additive".
   - A rolling-window count without spacing is optimistic for the
     sub-tFAW peak.
4. **PuD raises more wordlines per unit time than refresh**, and without
   vendor staggering.
   - Our 16-Bank trace has 26 `ACT_PUD*` plus 16 senses per 26 CK (§10.1):
     ≈ 6.5x the tFAW wordline rate and ≈ 3x the refresh row rate.
5. **Commercial PIM never exempts activations.**
   - Newton gangs 4 per tFAW.
   - NeuPIMs: 4 banks "due to the power constraints (i.e., tFAW)".
   - HBM-PIM keeps baseline timing.
   - AiM's ACT16 provision is unknown.

### 16.3 Which rail, and which accounting unit

- **Evidence ranking [D/inference]:**
  - For **DDR4/DDR5**, no source isolates the binder.
  - Post-2010 sources that discuss DDR4-class parts name sensing current
    (Mukundan) or both rails (Newton, AMD).
  - VPP-only statements are older, LPDDR, or about test modes.
  - Page-size scaling implicates both rails.
  - The supportable reading is **"both rails, unknown ratio", with the
    array supply at least co-binding on DDR4**.
- **Accounting unit, by rail:**
  - *Array supply* → **sensing events** (subarrays amplified), plus a small
    restore term per extra connected cell.
  - *VPP* → **wordline charge**. For an extra row in an already-selected
    subarray, that is a fraction (≈ 0.2–0.3 by Proebsting/Ha) of a full
    ACT's VPP, not 1. For a row in a newly selected subarray it is ≈ 1.
  - *Energy budget* → (average/thermal, AttAcc/GradPIM style) is a
    separate, slower constraint.
- **Convergence [D]:** with fractional VPP weights `w ≈ 0.2–0.3`:
  - MAJ3 costs 1 + 2w ≈ 1.4–1.6 VPP ACT-eq vs 1.4 array ACT-eq;
  - RowCopy costs 1 + w ≈ 1.2–1.3 vs 1.2.
  - The two rails then give nearly the same budget. Only `w = 1` (the
    §12 VPP token) separates them.

### 16.4 Judgment

- **The "every raised wordline = 1 ACT" model:**
  - It is the most pessimistic physically motivated model, and more
    pessimistic than every published PuD treatment.
  - It is an **upper bound on VPP cost**, conditional on `w = 1`. Proebsting
    and SiMRA argue against `w = 1`; burn-in patents show only that the
    load is additive.
  - It is **not** the right reference.
- **Most defensible reference:** per-subarray activation events against the
  4-per-tFAW budget, with tRRD-like spacing between events.
  - Weights: 1 per sensing event per subarray, about 0.2 per extra raised
    row in a selected subarray, `x k`.
  - This is the third pass's `token-array` (weights 0.2, 0.2, 1, 1, 1, 0
    `x k`): BLP 124 (−51%), SALP 125 (−55%) [M, §12].
  - It matches JEDEC semantics, where one ACT is one sensing event of a
    page. It matches the fine-grained-activation literature, the DDR4-era
    sensing-current sources, and the `w ≈ 0.2–0.3` VPP reading.
  - It is the strictest model a PuD reviewer is likely to accept as
    physical.
  - Open check: the opt-in token mode applies no nRRD to PuD commands
    (§12), so the spacing part is not yet modelled.
- **Defensible range, with expected reception:**

  | Model | Result vs free | Expected reception |
  | --- | --- | --- |
  | Unconstrained (PRADA, SIMDRAM, upstream Ramulator 2) | 0% | Accepted by most of the field. Now attackable: ELP2IM, pLUTo, Proteus, PipeDRAM and a 2026 power-delivery survey (secondary) name the constraint |
  | Refresh-rate envelope (≈ 8 events per tFAW on DDR4 8Gb) | [U] not simulated | Datasheet-backed. Optimistic, because it lacks vendor staggering |
  | Per-command counting (MIMDRAM gem5: AAP = 1 slot; HiRA, C2M) | ≈ (ii-a)/(ii-b): BLP −27%, SALP 0 or −35% | Has published precedent; easy to defend as "what the field's simulator does" |
  | Sensing-event / array token (reference) | BLP −51%, SALP −55% | Physical, explainable |
  | Per-wordline VPP token | BLP −72%, SALP −75% | Likely challenged as overly pessimistic unless framed as a bound. Comparable to ELP2IM's −83% for Ambit, which passed review at HPCA |

## 17. What is known and unknown on instantaneous current (item B)

**Known:**
- SiMRA's average module power for 2–32-row APA in one subarray (method not
  public).
- Datasheet time-averages (IDD/IPP).
- Design statements that four ACTs per tFAW stress VPP and sensing supplies
  (§13.5).
- Burn-in patents: many simultaneous wordlines exceed boost capability.
- Refresh runs at about 2–2.5x the tFAW row rate under vendor staggering.

**Unknown [U]. No paper or patent found measures or simulates:**
- the instantaneous VPP or VDD current, or the droop, of TRA/MAJ/APA;
- multi-bank or multi-subarray activation above the tFAW rate;
- PuD error rates as a function of activation rate.

Measurement infrastructure is the limiting factor:
- VAMPIRE reads averages "every hundreds of microseconds".
- DRAM Bender's rail-shunt setup is "work-in-progress".
- The Yağlıkçı DSN'22 setup removed the VPP shunt.

The SiMRA extended version holding the Fig. 5 method was not found.

## 18. What this means for our paper (item D)

- **Frame the limit as a new, quantified observation, not an assumption.**
  - Most PuD works (31 of 43) ignore it; 4 assume it away.
  - Prior work that did apply it found large losses (ELP2IM: Ambit −83%;
    pLUTo −20% for one query).
  - State this survey's finding: no published PuD model or artifact counts
    multi-row activations per wordline, and none measures concurrent PuD
    current.
- **Report a band, not a point.**
  - Unconstrained, i.e. the field's convention and an upper bound requiring
    vendor validation.
  - Per-command (published simulator practice).
  - **Sensing-event reference.**
  - Per-wordline VPP bound.
  - Add a sweep of the extra-wordline weight `w` ∈ {0.2, 0.5, 1}, which
    joins the reference to the bound.
  - Report BLP and SALP separately, as before.
- **To avoid the "overly pessimistic" dismissal:**
  - Do not make per-wordline the headline.
  - Show that conclusions that survive the reference model are robust.
  - Cite Proebsting, Chatterjee, Sectored DRAM, FGDRAM and SiMRA for why
    the extra wordline is fractional.
- **To avoid the "ignores a real constraint" attack:**
  - Cite the design sources: Gillingham, Hynix KR20110060719A, Newton,
    Mukundan, AMD, GDDR6 datasheet.
  - Cite ELP2IM's and NeuPIMs' precedent.
  - Show where the unconstrained result depends on exceeding about 2x the
    refresh-demonstrated row rate.
- **State plainly what would settle it:** VPP and VDD rail shunts
  sampled at ≥ 100 MHz, or droop probes, plus error rate, for TRA/MAJ in
  1–16 Banks and `k` subarrays at rates of 1–8 events per tFAW on DDR4
  (DRAM Bender class), or a vendor statement.

## 19. Where this pass contradicts earlier sections

1. **§1.2:** "Ambit … SIMDRAM … MIMDRAM … PipeDRAM: All use CACTI + 22%"
   and "None models tFAW".
   - Ambit MICRO'17 used the **Rambus** model.
   - The Buddy TR and Seshadri thesis state that the controller "adheres to
     power constraints like tFAW".
   - MIMDRAM's gem5 code **enforces** tRRD and tXAW on AAPs.
2. **§1.3 summary** ("Every PuD simulator surveyed … leaves PuD activations
   unconstrained"): false for MIMDRAM's gem5, ELP2IM's evaluation and
   Count2Multiply. It remains true for SIMDRAM, Proteus, pLUTo (headline),
   PipeDRAM, PRADA, PAGE and upstream Ramulator 2.
3. **§1.2:** "ComputeDRAM/RowClone: not checked". Now checked: both are
   silent (§13).
4. **§9.2 / §9.3** use Proebsting's 20 pC as wordline charge per ACT. The
   full passage attributes most of that charge to **array select lines**
   (7.5 pF vs a 1.5 pF wordline). This undercuts §10.1's VPP weight of 1
   per `ACT_PUD`/`ACT_PUD_OC` in an already-selected subarray.
5. **§9.1 / §12** treat the VPP generator as the best-sourced binder and
   make the VPP token the reference. This pass finds:
   - the VPP-specific sources predate DDR4's external VPP or concern LPDDR
     or test modes;
   - DDR4-era sources name sensing current or both rails.

   The reference should be the sensing-event (array) token, with the VPP
   token as the pessimistic bound (§16.4). The §12 suggested paper wording
   ("VPP-rail model; array-rail model as sensitivity") should be inverted.
6. **§10.3** quotes pLUTo's tFAW sentence without noting that its headline
   results use **tFAW = 0** and its tFAW code penalty does not scale with
   parallelism.
7. **Minor:**
   - FracDRAM is MICRO'22, not ISCA'22.
   - PipePIM is TCAD 2024.
   - The 22% genealogy is in §14.

## 20. Not obtained

| Source | Attempts |
| --- | --- |
| DRISA (MICRO'17) | arXiv (none), ACM DL / IEEE (403); a search snippet claims "the power budget is a hard constraint" [U, unverified, do not cite] |
| SCOPE (MICRO'18), ROC (DAC'19) | dblp / Xplore only, no open copy |
| Ali et al., in-DRAM bit-serial addition (TCAS-I 2020); "dual-contact cell" paper | no open copy; dual-contact paper not identified (needs title) |
| Half-DRAM (ISCA'14), PRA (HPCA'17) | typeset/scispace, author pages (404), ACM/IEEE blocked |
| SiMRA extended version (Fig. 5 method) | arXiv 2405.06081 has only v1; PULSAR v1/v2 lack it |
| Proteus ICS'25 camera-ready | arXiv v2 read; §5.5 identical in the Oliveira thesis |
| GDDR6-AiM ISSCC'22, HBM-PIM ISCA'21 / ISSCC'21, PipePIM TCAD'24, TransPIM, AXDIMM | paywalled or HTML only |
| JESD79-4/JESD79-5 tFAW rationale, LPDDR5 tFAW | not public / not found |
| Not re-verified this pass | Vogelsang MICRO'10, Ha thesis, D. Wang thesis, Voltron, Yağlıkçı DSN'22 numbers beyond those quoted above |

Semantic Scholar returned HTTP 429 throughout. IEEE-only PuD papers outside
the named list may be under-sampled.


---

# Fifth pass (2026-11-26): PuD compute under-utilisation under tFAW (Banks x `k`)

Question (user): with Bank-level (BLP) and subarray-level (SALP, PAGE-style
lockstep `k`) parallelism, how much provisioned PuD compute does tFAW leave
unused? Labels as in the fourth pass ([S] source, [C] code, [D] derived,
[M] measured, [U] unknown). Scripts, data and figures:
`experiments/pud_peak_power/utilisation.py`, `figures.py`,
`data/utilisation-grid.csv` (one row per workload x mode x Banks x `k`),
`data/utilisation-constants.csv`, `fig/`.

## 21. The headline model (one rule, two cases)

- **Rule.** One PuD primitive (RowCopy, MAJ3, MAJ5, NOT, NOT_COPY)
  executing on one subarray counts as one ACTIVATE; a rank may start at most
  four such subarray-primitives in any rolling tFAW window. A `k`-subarray
  lockstep primitive therefore counts as `k`.
- **Case A** (tFAW not applied to PuD): the accepted default (`exempt`;
  PRADA and the field's convention).
- **Case B** (tFAW applied with the rule): controller
  `pud_activation_window = primitive_strict`, `pud_activation_k_exponent = 1`
  (series `strict-wk`). The charge is taken at the Request's first command
  and must fit in the remaining four-per-window budget.
- **`k` > 4 is not allowed under B.** tFAW permits at most four ACTIVATEs in
  any rolling window. A `k`-subarray primitive is `k` activations at the same
  instant, so any `k` > 4 puts more than four into one window. Feasible SALP
  degrees are `k` ∈ {1, 2, 4}. The `k` ∈ {8, 16, 32, 64} cells are marked
  "not allowed under tFAW" and are not simulated (the simulator rejects such
  a command; test `test_strict_primitive_weight_above_four_never_issues`).
- **Closed form [D].** `T_p` = mean isolated primitive duration (first
  command → terminal PRE + `tRP`). Score: 68.3 CK; FP8 ADD: 66.3; RowCopy:
  62.0. tFAW = 26 CK.
  - BLP saturates at `N* = 4·T_p/tFAW` concurrently active subarrays: 10.5
    (Score), 10.2 (ADD), 9.5 (RowCopy).
  - SALP cannot exceed four simultaneous subarrays: `k ≤ 4`.
  - Banks x `k` share one budget: `N_eff ≤ min(Banks·k, N*)`. One `k = 4`
    primitive uses the whole window, so across Banks at most one starts per
    tFAW (two at `k = 2`, four at `k = 1`). BLP saturation is therefore
    `N*/k` Banks: 10.5 at `k = 1`, 5.3 at `k = 2`, 2.6 at `k = 4` (Score).
  - Case A's only cap is the command bus (one command per CK):
    `N_eff ≤ k·T_p/c`, with `c` = 3.66 commands per primitive (Score), i.e.
    18.7 Banks at any `k`. It is soft: contention already costs 7% at 16
    Banks.

## 22. Metrics (definitions usable in a paper)

- **Primitive busy interval:** from the issue of the Request's first
  activation command (`ACT_PUD_OC` / `ACT_PUD_S_OC`) to the completion of its
  terminal PRE (PRE issue + `tRP`). A `k`-primitive keeps `k` subarrays busy.
- **Observation time `T_obs`:** the PuD phase span, from the first primitive
  start to the last completion. In these synthetic traces work is queued for
  every Bank throughout.
  - The requested in-flight conditioning ("at least one primitive in
    flight") is also computed (`n_eff_time_inflight`).
  - It is unsuitable whenever every subarray waits for the window at once,
    because it excludes exactly those stalls. Example (alternative
    "amortised" accounting, 1 Bank, `k = 64`): in-flight N_eff = 244 > 64
    provisioned, against a span-based 9.5.
  - For A and B the two conditionings agree to < 0.1%.
- **`N_eff` (time-based)** = Σ over subarrays of busy time ÷ `T_obs`.
- **`N_eff'` (throughput-based)** = throughput ÷ isolated single-subarray
  throughput of the same program. It equals the **productive** N_eff,
  Σ (isolated duration of each executed primitive) x `k` ÷ `T_obs`,
  identically (same programs, same isolated reference).
- **Utilisation** `U = N_eff / (Banks·k)`; under-utilisation `1 − U`.
- **Suggested paper wording:** "Utilisation is the average number of
  concurrently computing subarrays, normalised to the number provisioned
  (Banks x k), over the PuD phase. A subarray computes from the first
  activation of a PuD primitive to the completion of its closing precharge.
  We count only productive time, i.e. each primitive contributes its
  isolated execution time, so a primitive stalled between its own commands
  is not credited for the stall."
- **Which N_eff to use:** the productive one (`N_eff'`).
  - Time-based minus productive is the time a primitive spends stalled
    between its own commands.
  - A and B (charge at the first command, so no mid-primitive stalls): the
    gap is ≤ 1.2% under B and ≤ 7.9% under A at 16 Banks (bus contention
    delays phase commands). Score 16x1: 14.93 vs 14.35.
  - Accountings that charge mid-primitive commands (`token-*`, `sense_k`):
    the gap is up to 96%. Time-based N_eff then credits primitives frozen in
    charge-sharing state.
- **Idle attribution** per subarray-time:
  - productive / stretched (inside a primitive) / waiting with work queued
    (between primitives) / no work (outside the Bank's span).
  - **By differencing:** the bus part of a cell is what A loses in the same
    cell besides no-work; the tFAW part is B's remaining loss.
  - **Directly (strict and amortised modes):** the ledger is replayed from
    the trace, and the fraction of queued waiting during which the window
    was full is counted. The replay also asserts the window invariant.
  - The two agree where the bus is idle (Score 4x4: 34.5% vs 34.4%; 8x4:
    67.1% vs 67.0%).
  - At 16 Banks the direct share is larger (16x1: 32.6% vs 29.0%; 16x4:
    83.3% vs 77.0%). Under B the bus is no longer contended, so part of A's
    bus loss does not occur; differencing is the tFAW-minimal attribution.
  - No unlimited-bus variant was built: a channel command-bus change would
    be a shared scheduler change.

## 23. Results [M]

Setup:
- Synthetic PuD-only traces: every active Bank runs the program in one
  CHAIN (one Request in flight per Bank).
- NoRefresh; DDR4-2400R 8Gb x8, one rank; 1,024-row subarrays, 64 per Bank.
- `pud_subarray_set_ideal` for every cell, which is needed for `k > 16`. For
  `k ≤ 16` it is byte-identical to `pud_subarray_set_max = 16` (checked at
  4x4, 16x16 and 2x8).
- Workloads:
  - `score`: the e2e Score row-set, FP8 E4M3, MUL-type mix, 318 primitives
    x 4;
  - `fp8add`: the generator's `fp8-e4m3-add`, default physical layout, 1,331
    primitives;
  - `rowcopy`: 1,272 single-destination RowCopies, the shortest primitive.
- All 1,890 cells are present in the CSV (3 workloads x 18 modes x 35):
  - 1,680 are simulated;
  - 210 are strict-mode cells with weight > 4, marked infeasible and not
    simulated.
- Peaks are per DIMM, from the plugin's spreading model (E §6). `linear` =
  `E·k` (reference); `primary` = `E·(0.496+0.504k)`.

### 23.1 Under-utilisation, Banks x `k` (Score; time-based, throughput-based in parentheses where they differ by ≥ 1 point)

Case A (tFAW not applied):

| k \ Banks | 1 | 2 | 4 | 8 | 16 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0% | 0% | 0% | 0% | 7% (10%) |
| 2 | 0% | 0% | 0% | 0% | 7% (10%) |
| 4 | 0% | 0% | 0% | 0% | 7% (10%) |
| 8 | 0% | 0% | 0% | 0% | 7% (10%) |
| 16 | 0% | 0% | 0% | 0% | 7% (10%) |
| 32 | 0% | 0% | 0% | 0% | 7% (10%) |
| 64 | 0% | 0% | 0% | 0% | 7% (10%) |

Case B (tFAW applied, strict; tFAW-attributable part by differencing in
brackets):

| k \ Banks | 1 | 2 | 4 | 8 | 16 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 0% | 0% | 0% | 0% | 36% [29%] |
| 2 | 0% | 0% | 0% | 35% [35%] | 67% [60%] |
| 4 | 0% | 0% | 35% [34%] | 67% [67%] | 84% [77%] |
| 8–64 | not allowed | not allowed | not allowed | not allowed | not allowed |

Other workloads under B (same layout, `k` ∈ {1, 2, 4}):
- FP8 ADD:
  - `k = 1`: 0/0/0/0/37%;
  - `k = 2`: 0/0/0/36/68%;
  - `k = 4`: 0/0/36/68/84%.
  - Under A: 6% (9%) at 16 Banks, else 0.
- RowCopy:
  - `k = 1`: 0/0/0/0/40%;
  - `k = 2`: 0/0/0/40/70%;
  - `k = 4`: 0/0/40/70/85%.
  - Under A: 7% (14%) at 16 Banks.

N_eff under B (Score):
- `k = 1`: 1.00, 2.00, 4.00, 7.97, 10.31 at 1, 2, 4, 8, 16 Banks;
- `k = 2`: 2, 4, 8, 10.4, 10.5;
- `k = 4`: 4, 8, 10.5, 10.5, 10.5.
- Under A, N_eff equals Banks x `k` up to 8 Banks and 0.93 x Banks x `k` at
  16 Banks (up to 955 at 16x64).

Figures (SVG + PNG):
- `fig/heatmap-underutil-{score,fp8add,rowcopy}`: A vs B, plus A's bus part
  and B's tFAW part;
- `fig/heatmap-util-*`;
- `fig/heatmap-neff-*`.

### 23.2 BLP (`k = 1`) and SALP (1 Bank), A vs B (Score)

| Banks | case | N_eff | N_eff' | U | throughput (sub-prim/µs) | bus util | avg W (linear) | tFAW peak total / dyn W (linear) | tFAW peak total W (primary) | tRC peak W | 1 µs peak W |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| 1 | A = B | 1.00 | 1.00 | 100% | 17.6 | 0.054 | 0.61 | 0.73 / 0.19 | 0.73 | 0.67 | 0.62 |
| 2 | A = B | 2.00 | 2.00 | 100% | 35.2 | 0.107 | 0.73 | 0.91 / 0.37 | 0.91 | 0.83 | 0.75 |
| 4 | A = B | 4.00 | 4.00 | 100% | 70.3 | 0.214 | 0.96 | 1.27 / 0.73 | 1.27 | 1.17 | 0.99 |
| 8 | A | 7.99 | 7.96 | 100% | 140.0 | 0.427 | 1.44 | 1.83 / 1.29 | 1.83 | 1.73 | 1.49 |
| 8 | B | 7.97 | 7.94 | 100% | 139.6 | 0.426 | 1.44 | 1.82 / 1.28 | 1.82 | 1.71 | 1.49 |
| 16 | A | 14.93 | 14.35 | 93% | 252.4 | 0.769 | 2.17 | 2.68 / 2.14 | 2.68 | 2.55 | 2.29 |
| 16 | B | 10.31 | 10.19 | 64% | 179.1 | 0.546 | 1.69 | 2.59 / 2.05 | 2.59 | 2.53 | 1.91 |

| `k` | case | N_eff | U | throughput | avg W linear | tFAW peak total W linear / primary | tRC W | 1 µs W |
| ---: | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| 1 | A = B | 1 | 100% | 17.6 | 0.61 | 0.73 / 0.73 | 0.67 | 0.62 |
| 2 | A = B | 2 | 100% | 35.2 | 0.73 | 0.92 / 0.82 | 0.83 | 0.75 |
| 4 | A = B | 4 | 100% | 70.3 | 0.96 | 1.29 / 1.02 | 1.17 | 1.00 |
| 8 | A | 8 | 100% | 140.6 | 1.43 | 2.05 / 1.41 | 1.86 | 1.49 |
| 16 | A | 16 | 100% | 281.3 | 2.36 | 3.57 / 2.19 | 3.23 | 2.49 |
| 32 | A | 32 | 100% | 562.5 | 4.23 | 6.60 / 3.76 | 5.97 | 4.47 |
| 64 | A | 64 | 100% | 1125.1 | 7.97 | 12.66 / 6.89 | 11.45 | 8.45 |
| 8–64 | B | not allowed | | | | | | |

- FP8 ADD and RowCopy give the same pattern.
  - BLP, B, 16 Banks: N_eff 10.13 (63%) and 9.54 (60%).
  - BLP, A, 16 Banks: 15.03 / 14.96.
  - SALP: A = B up to `k = 4`.
- **Peak power.** B at 16 Banks barely lowers the tFAW-window peak: 2.68 →
  2.59 W. The four primitives the window admits start together, so B limits
  the rate, not the burst. Average power falls with throughput (2.17 →
  1.69 W).
- **Saturation.**
  - BLP, A: N_eff stops tracking Banks between 8 and 16 Banks (bus, 0.77
    utilised).
  - BLP, B: saturates at `N*` = 10.5. The measured 10.3 at 16 Banks has a
    1.9% error against the closed form.
  - SALP, B: hard stop at `k = 4`.
- Figures:
  - `fig/neff-vs-degree-score` (y = x line);
  - `fig/util-vs-degree-score`;
  - `fig/waterfall-score` (provisioned → after bus → after tFAW: 16x1:
    16 → 14.9 → 10.3; 16x4: 64 → 59.7 → 10.5; 4x4: 16 → 16 → 10.5);
  - `fig/peak-vs-degree-score`.

### 23.3 Closed form vs simulation

`N_eff' ≈ min(Banks·k, k·T_p/c, window cap)`, with window cap
`k·T_p·⌊4/w⌋/tFAW` (strict) or `4·T_p·k/(tFAW·w)` (amortised), weight
`w = k^α`.

Error |pred/N_eff' − 1| over all simulated cells:

| Accounting | mean | max | Note |
| --- | --- | --- | --- |
| B and every strict, amortised or split variant | ≤ 0.6% | 3.1% | |
| A | 2.6% | 16% | The bus cap is soft: contention loses 7–14% at 16 Banks before the bus saturates (utilisation 0.77) |
| `token-array` | 14% | 67% | The units ledger quantises fractional weights per window (1.2·k at `k = 2` fits once per window, not 1.67 times); the closed form ignores this |

## 24. Is `k` > 4 possible at all under tFAW?

**Ledger semantics in the code [C]** (`src/ramulator/dram/device.cpp`,
`activation_window_ready` / `record_activation`, lines 350–400 at this
commit).
- The pre-existing count/token modes (`sense_k`, `all_k`, `token`) are an
  *amortising* ledger:
  - A command of `u` units may issue when `live + min(u, 4) ≤ 4` (L378).
  - So a command with `u > 4` issues as soon as the window is **empty**.
  - It then records `⌈u/4⌉` chunks of four units expiring at
    `t + nFAW·(i+1)` (L394–395). This blocks the rank's window for
    `⌈u/4⌉·nFAW`.
  - `sense_k` at `k = 16` therefore issued one 16-subarray burst per
    4·tFAW. That is the ≈ 182–185 sub-prim/µs of §2.4 and §12.
- The new modes are:
  - `primitive_strict[_rrd]`: the whole weight must fit (`live + w ≤ 4`);
    `w > 4` throws "never fits".
  - `primitive[_rrd]`: amortised; each charge holds one of four slots for
    `⌈w·nFAW⌉`.
  - The amortised and pre-existing ledgers have the same sustained rate. In
    a steady stream they give the same throughput (`amort-wk` 184.7 vs
    `sense_k` 181.7–184.8).
  - Both admit an instantaneous burst of `k` subarrays.

**Two readings.**
- **Strict** ("`k` simultaneous ACTs"):
  - `k ≤ 4` is feasible.
  - With the page-size weight `k^α`, `k^α ≤ 4` gives `k ≤ 14.7`, i.e.
    `k ≤ 8`.
  - With weight 1, `k` is unlimited.
  - Under tRRD, `k` simultaneous ordinary ACTs violate tRRD for any
    `k ≥ 2`. Our `-rrd` variants space only charges of different Banks; a
    lockstep command is not spaced. So even `k = 2..4` is beyond the
    datasheet's stated envelope.
- **Amortised** ("one big-page ACT"): any `k` issues. The window is
  stretched by `w`, which limits the sustained rate (1 Bank: N_eff =
  min(`k`, 10.5) under weight `k`) but permits a burst of `k` subarrays.

**Physical argument.**
- **Design point [D, from datasheet timings; no waveform source, U].**
  - Four full-page ACTs at least `tRRD_S` = 3.3 ns apart, within `tFAW` =
    21 ns.
  - Restore lasts about `tRAS` (32 ns), so up to four pages can be in their
    sensing/restore phase at once.
  - Sense-onset current spikes are separated by ≥ 3.3 ns. The DDR4 tRRD_S /
    tRRD_L rationale itself is not published (§9.4).
  - A lockstep `k`-command puts `k` onsets at the same instant. Rambus:
    "With multiple banks simultaneously doing a row sense, the current spike
    effect can be additive" (§16.2).
  - So the supply is designed for about four pages *spread* over 21 ns, not
    `k` pages coincident.
- **PAGE [S, §4.1 p.4; §5.1].**
  - "Mat-level parallelism could increase the current load on DRAM core
    power supply. To relieve the overhead and achieve an adjustable
    trade-off between performance and power, activating 1/2/4/8/16 mats can
    be configured".
  - It neither claims nor describes a re-provisioned supply, and lists no
    tRRD/tFAW (Table 1).
  - Its power model is undisclosed ("For confidentiality reasons, the
    details of power model and mat size are not disclosed").
  - It needs a new hierarchical WL decoder anyway, so it is not an
    unmodified chip.
- **Newton §III-D [S, re-verified in the fourth pass].**
  - "To reduce tFAW, the internal LDO … and the DC-DC pump driver strength
    must be increased", at "higher die area".
- **Burn-in patents** (Mitsubishi US5917766A, US6414890B2, KR19990014168A)
  [S, fourth pass].
  - Driving many wordlines at once exceeds the boost supply. Designers use an
    external supply in test mode or accept µs settling.
- **Chatterjee HPCA'17** [S, re-verified this pass, p.5 of the UT Austin
  copy].
  - "each activate places a lower burden (approximately 1/8th the baseline)
    on the charge pumps … in the same tFAW period, the subchannels
    architecture can perform 32 activate operations while the baseline can
    only perform 4", while "activates are still subject to tRRD" (p.6).
  - It also says, of SALP: "since SALP keeps the row size and thus the
    activate current unchanged, only four activates can be performed in a
    tFAW period" (p.10).
  - Its 1/8 is an authors' estimate ("approximately"), not a measurement.
  - It supports scaling the budget per amount of array activated, which is
    the linear `k` rule, and the strict reading for full-row SALP.

**Conclusion.**
- On an unmodified power-delivery design (JEDEC semantics, full-page
  subarrays), `k > 4` lockstep activation is not permitted.
- Even `k = 2..4` relies on coincident onsets that tRRD exists to prevent.
- `k > 4` becomes possible only if:
  - (a) each subarray's activation draws a fraction of a page, e.g. mat or
    partial-row activation à la Chatterjee, so that `k` x fraction ≤ about
    four pages per window; or
  - (b) the supply is re-provisioned (Newton: stronger LDO and pump, more
    area); or
  - (c) a vendor validates the headroom. Refresh shows that about 2x the
    tFAW row rate is carried when the vendor staggers it (§16.1).
- Otherwise the cost is the B column:
  - `k` buys nothing beyond 4;
  - at `k = 4` one primitive fills the window;
  - a controller that splits `k > 4` work into groups of four (§25) leaves
    `1 − 4/k` of the provisioned subarrays idle at one Bank.

## 25. Sensitivity / alternative accountings (not the headline)

Score, `N_eff'` (throughput-based under-utilisation):

| Accounting | 16x1 | 8x2 | 1x4 | 16x4 | 1x16 | 1x64 | 16x64 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A: exempt | 14.4 (10%) | 15.9 (0%) | 4.0 (0%) | 57.4 (10%) | 16.0 (0%) | 64.0 (0%) | 919 (10%) |
| **B: strict, weight `k`** | 10.2 (36%) | 10.4 (35%) | 4.0 (0%) | 10.5 (84%) | n/a | n/a | n/a |
| B + tRRD between Banks | 10.2 (36%) | 10.5 (35%) | 4.0 (0%) | 10.5 (84%) | n/a | n/a | n/a |
| B-split: `k > 4` as serial groups of 4 | as B | as B | as B | as B | 4.0 (75%) | 4.0 (94%) | 10.5 (99%) |
| amortised big-page ACT, weight `k` | 10.2 (36%) | 10.3 (35%) | 4.0 (0%) | 10.5 (84%) | 10.5 (34%) | 10.5 (84%) | 10.5 (99%) |
| weight 1 per primitive (MIMDRAM gem5-like) | 10.2 (36%) | 15.9 (1%) | 4.0 (0%) | 40.8 (36%) | 16.0 (0%) | 64.0 (0%) | 652 (36%) |
| amortised weight `k^0.515` (page size) | 10.2 (36%) | 13.9 (13%) | 4.0 (0%) | 20.2 (68%) | 16.0 (0%) | 64.0 (0%) | 79.1 (92%) |
| strict weight `k^0.515` | 10.2 (36%) | 10.4 (35%) | 4.0 (0%) | 10.5 (84%) | n/a (`k ≤ 8`) | n/a | n/a |
| sensing-event token (array rail, units ledger) | 7.1 (56%) | 5.7 (64%) | 3.6 (10%) | 5.7 (91%) | 7.1 (55%) | 7.1 (89%) | 7.1 (99%) |
| per-wordline token (VPP rail) | 4.1 (75%) | 4.1 (75%) | 3.1 (22%) | 4.1 (94%) | 4.1 (75%) | 4.1 (94%) | 4.1 (100%) |
| 1 unit at the sensing command (+tRRD) | 10.4 (35%) | 15.8 (1%) | 4.0 (0%) | 41.7 (35%) | 16.0 (0%) | 64.0 (0%) | 667 (35%) |

Full matrices are in the CSV (also `-rrd` and `sense_k` series). The figure
is `fig/heatmap-underutil-sensitivity-score`.

- **tRRD:**
  - Spacing charges of different Banks by `tRRD_S`/`tRRD_L` changes nothing
    material (≤ 1.5%).
  - The sustained rate of 4 per 26 CK is below 1 per `tRRD_S` (4 CK).
- **B-split** is realised in the trace: each `k`-primitive becomes `k/4`
  Requests of `k = 4` on aligned subarray sets `s0 = 4g`, in the same Bank
  CHAIN, each charged 4 strictly.
  - This simulator executes one PuD Request per Bank at a time. Verified: two
    CHAINs on disjoint subarray sets of one Bank serialise.
  - So a Bank's groups are serial. SALP at one Bank gives N_eff = 4 for every
    `k ≥ 4`: the four-subarray group size binds, not the window rate.
  - Overlapping groups within a Bank would need a model change and is not
    simulated.
- **Amortised vs B-split.**
  - Same sustained window rate (both reach 10.5 at 16 Banks).
  - Amortised allows a `k`-subarray burst, so one Bank reaches 10.5.
  - B-split never has more than four subarrays of a Bank active, so one Bank
    reaches 4.
- **Page-size relation.**
  - Page size is the number of bits sensed per ACTIVATE per chip: x4/x8/x16 →
    ½K/1K/2K. The datasheet lengthens tFAW for larger pages, because more
    bitlines are amplified per activation.
  - Micron 8Gb DDR4 [S, Table 161/162, PDF pp.357, 369], effective
    `max(nCK·tCK, ns)`:
    - DDR4-2133 to -3200: tFAW(1K) 21 ns, tFAW(2K) 30 ns, giving
      f = 1.43 and α = log2 f = 0.515.
    - DDR4-1866: 23 / 30 ns, α = 0.38 (2K at its 28-CK floor).
    - DDR4-1600: 25 / 35 ns, both at the CK floor, α = 0.49.
    - The ½K value equals the 16-CK floor in every bin (20, 17.1, 15,
      13.3, 12, 10.9, 10 ns), so it carries no power information and is
      excluded.
    - tRRD_S 1K/2K at 2400: 3.3 / 5.3 ns (ratio 1.6); tRRD_L 4.9 / 6.4 ns
      (ratio 1.31).
  - DDR5 1K/2K (§13.5, SK hynix, ratio ≈ 1.25, α ≈ 0.32) was not
    re-verified this pass; public Micron/JEDEC copies were not obtainable.
  - It is not used in the headline. Applying a page-size relation measured
    for one 2x step to `k` lockstep subarrays is a second assumption, and
    beyond 2x it is an extrapolation.
  - Counter-evidence for sublinear scaling, i.e. for linear:
    - Chatterjee: 32 ACT per tFAW at 1/8 row, re-verified;
    - FGDRAM: per-byte rate;
    - Sectored DRAM: 32 sectors per window;
    - PAGE: "almost linearly".
- **Weight 1** (the user's MIMDRAM-like per-primitive accounting) caps only
  BLP (36% at 16 Banks) and never SALP.

**What holds for every accounting that applies a window:**
- BLP at `k = 1` saturates at about 10 concurrent subarrays (36–40% unused
  at 16 Banks; the token models are worse).
- Every multi-Bank configuration with Banks x `k` ≥ 16 and weight ≥ `k`
  is window-bound.

**What depends on the choice:**
- whether SALP is limited at all (weight 1, sense: no);
- whether `k > 4` is allowed (strict: no);
- how much `k` adds beyond the BLP cap (k^α: some; `k`: none).

## 26. Limits and implementation notes

- **Limits:**
  - Synthetic PuD-only workloads with identical programs per Bank.
  - NoRefresh.
  - 1,024-row subarray profile; 512-row geometry out of scope.
  - Lockstep `k`-commands assumed legal: PAGE's design, and lockstep onsets
    are not spaced.
  - No measured current. Peaks are from the IDD-based spreading model, not a
    waveform.
  - Bank-serial PuD execution: groups within one Bank cannot overlap.
- **Implementation [C]:**
  - New controller modes `primitive`, `primitive_rrd`, `primitive_strict`
    and `primitive_strict_rrd`.
  - New parameter `pud_activation_k_exponent` (double, default 1,
    range 0–4). Python wrappers match `codegen`.
  - Charge = `k^α` at occurrence 0 of a PuD compute Request. Movement is
    uncharged.
  - Why the first command: every compute Request has exactly one (its only
    `ACT_PUD_OC`/`ACT_PUD_S_OC`). Gating the start never stalls a primitive
    mid-sequence with raised wordlines. MIMDRAM's gem5 also records its
    tXAW slot at AAP issue.
  - The existing `sense` mode charges at the sensing command. Every
    primitive has exactly one, so it is also one unit per primitive, but it
    stalls MAJ primitives mid-sequence; it is kept as a sensitivity series.
  - The default `exempt` is unchanged. Byte-identical checks:
    - synthetic 16x1, 1x16, 4x4 (AllBank refresh), 2x8;
    - re-simulated e2e traces at `k` = 1, 4, 16 (commands, energy,
      stats).
  - Tests: `tests/unit_tests/test_pud_activation_window.py`, 25 new cases (42 total):
    one charge per Request; ≤ 4 per window with conventional ACTs; tRRD
    only in `-rrd`; weight 1 ignores `k`; slot holding `⌈w·nFAW⌉`; strict
    fit and infeasibility; strict = amortised at weight 1; invalid exponent.

## 27. End-to-end GEMV at 16 Banks: `k` = 1, 2, 4, Case A vs B [M]

**Workload (what was simulated).**
- MHA `gpt3-6.7b` (G = 1) decode-step attention: Score (q·Kᵀ) and Context
  (s·V) GEMVs, FP8 E4M3, existing arithmetic (L0), L = 2,048.
- Load F4 (B = 16, 64 instances per channel; existing e2e convention,
  `experiments/pud_e2e_results/sweep.py`). C_sys = 8.
- (d,u) = (2,2) (headline) and (4,1) (second point: write-heavy instead of
  readback-heavy). Both give 64 x 65,536 instance columns = exactly 64
  subarrays. Layout summary, asserted for all 12 runs: 16 Banks used at every
  `k`; 4 sequential row-sets per Bank at `k = 1`, 2 lockstep pairs at
  `k = 2`, 1 lockstep quad at `k = 4`; every row-set full. Same FLOPs
  (67.1 MFLOP per channel) at every `k`.
- (2,2) is the fastest F4 point that fills 16 Banks x 4 subarrays at
  `k` ≤ 4 (3,084 µs at `k = 4`; the F4 optimum (2,4) at `k = 8` is 3,037 µs).
- Case A: `exempt` (default). Case B: controller
  `pud_activation_window = primitive_strict`, `pud_activation_k_exponent =
  1`, now passed through the e2e runner (`--activation-window`).
- **Refresh on (AllBank), as in all e2e runs.** A NoRefresh series is
  given for attribution (`data/e2e-gemv-norefresh.csv`).
- Case A reproduces the existing grid exactly (`grid-e4m3-F4.csv`: 3,084.1 /
  3,589.5 / 3,632.0 µs).
- Processor-only baseline (simulated, same load): **2,637 µs** per step.

**Definitions.**
- PuD phases = `pud_score_0` + `pud_context_0` (phase start to end).
- Utilisation `U` = average active subarrays ÷ (16 x `k`). Active = executing
  a PuD primitive, credited with its **isolated** duration (productive
  N_eff, §22). Isolated durations: each program alone on one Bank,
  NoRefresh, from the command trace.
- Whole-step `N_avg` = the same numerator over the whole step.
- Cross-check: time-based N_eff (first command → terminal PRE + tRP, from
  the `CmdTraceRecorder` trace of a re-simulation that reproduces the run's
  cycles and plugin peaks exactly).
- FLOPS = logical 2·M·K·N of both GEMVs (H §8). PuD-phase GFLOPS = FLOPs ÷
  PuD-phase time; end-to-end GFLOPS = FLOPs ÷ step time. Both for one
  channel (one DIMM); system = x C_sys.
- **Power per chip** = per-DIMM value ÷ 8. The plugin record has
  `chips = 8`, and every command on this path acts on all 8 chips in
  lockstep. The I/O term is included in per-chip "total" and "dynamic" (it
  is specified per DIMM burst, 11.3 pJ/bit x 512 bit; apportioned equally,
  1/8 per x8 chip, i.e. 64 bits each).
- Envelopes per chip: IDD7 = VDD·IDD7 + VPP·IPP7 = 1.2·228 + 2.5·16 =
  **313.6 mW**; tFAW envelope = 4·E/tFAW + P_ACT_STBY = **172.5 mW**.
- Linear `k` rule (`*_upper`, E·k) is the reference; primary
  (E·(0.496 + 0.504k)) in parentheses. At `k = 1` they coincide.

### 27.1 Headline, (d,u) = (2,2), refresh on

| `k` | Case | PuD-phase GFLOPS (sys) | sub-prim/µs | step µs | e2e GFLOPS (sys) | PuD tFAW peak mW/chip | step tFAW peak mW/chip | avg active subarrays (time) | U | U step |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | A | 33.1 (265) | 249 | 4,602 | 14.6 (117) | 332 (332) | 590 | 13.85 (14.37) | 86.6% | 38.1% |
| 1 | B | 22.9 (183) | 172 | 5,509 | 12.2 (97) | 326 (326) | 590 | 9.57 (9.65) | 59.8% | 31.8% |
| 2 | A | 66.2 (530) | 497 | 3,590 | 18.7 (150) | 607 (475) | 607 | 27.69 (28.73) | 86.5% | 24.4% |
| 2 | B | 23.3 (187) | 175 | 5,454 | 12.3 (98) | 361 (306) | 590 | 9.75 (9.76) | 30.5% | 16.1% |
| 4 | A | 132.2 (1,057) | 992 | 3,084 | 21.8 (174) | 1,139 (747) | 1,139 | 55.28 (57.40) | 86.4% | 14.2% |
| 4 | B | 23.3 (187) | 175 | 5,452 | 12.3 (98) | 349 (306) | 590 | 9.76 (9.76) | 15.3% | 8.0% |

- Phase breakdown (µs), A at `k` = 1 / 2 / 4: PuD Score + Context 2,026 /
  1,014 / 508; write 924, readback 920, host accumulation 164, other host
  568 at every `k`.
- B: PuD 2,933 / 2,878 / 2,876; transfers and host are unchanged.
- Under-utilisation (PuD phases):
  - Case A loss (bus + refresh): 13.4–13.6% at every `k`. NoRefresh:
    9.4%, so refresh costs about 4 points.
  - tFAW-attributable (U_A − U_B): 26.8% / 56.1% / 71.1% at `k` =
    1 / 2 / 4.
- Other peaks per chip, PuD phases, linear (primary):
  - tRC: A 322 / 572 (449) / 1,093 (720); B 316 / 349 (306) / 348 (306).
  - 1 µs: A 290 / 514 (405) / 967 (640); B 259 / 268 (240) / 287 (238).
  - Dynamic-only tFAW peak: A 264 / 533 / 1,052; B 259 / 291 / 276.
- Step peaks:
  - Per DIMM, linear, tFAW window: A 4,719 / 4,858 / 9,109 mW; B 4,719 at
    every `k`.
  - Step tRC / 1 µs peaks per chip: A 544 / 572 / 1,093 and 458 / 514 / 967;
    B 544 and 456–458 at every `k`.
- Average power per chip, linear (primary):
  - Whole step: A 297 / 361 (334) / 408 (361); B 261 / 264 (246) /
    265 (238).
  - PuD phases: A 272 / 471 (375) / 869 (582); B 212 / 217 (183) /
    218 (167).
- Speed-up vs processor-only: A 0.57 / 0.73 / 0.86; B 0.48 at every `k`.
- Tokens/s per channel: A 3,476 / 4,457 / 5,188; B 2,904 / 2,933 / 2,935.

(4,1), same columns (A then B):
- PuD-phase GFLOPS: 24.9 / 49.6 / 99.3 vs 17.1 / 17.4 / 17.4.
- Step: 5,654 / 4,308 / 3,632 vs 6,874 / 6,808 / 6,804 µs; e2e GFLOPS
  11.9 / 15.6 / 18.5 vs 9.8 / 9.9 / 9.9.
- PuD tFAW peak per chip: 332 / 601 / 1,135 vs 326 / 360 / 349.
- Average active subarrays: 13.89 / 27.72 / 55.43 vs 9.56 / 9.73 / 9.74.
- U: 86.8 / 86.6 / 86.6% vs 59.8 / 30.4 / 15.2%.
- Write 1,846 µs, readback 460 µs.

Figures: `fig/e2e-gemv-2x2.{svg,png}`, `fig/e2e-gemv-4x1.{svg,png}`.
Data: `data/e2e-gemv.csv` (all columns, per chip and per DIMM),
`data/e2e-gemv-norefresh.csv`. Script: `e2e_gemv.py` (`run`, `analyze`,
`figure`).

### 27.2 Closed form vs simulation

- Program mix:
  - With d_s = d_c and u_s = u_c, the Score and Context programs have
    identical primitive sequences (3,934 per row-set for (2,2); 5,265 for
    (4,1)).
  - Isolated T_p = 66.9 CK (2,2) / 66.7 CK (4,1); c = 3.48 / 3.45 commands
    per primitive.
  - N* = 4·T_p/tFAW = **10.29 / 10.27**. Score vs Context differ by
    < 0.6% in N_avg.
- Case B:
  - Refresh on: 9.57 / 9.75 / 9.76 at `k` = 1 / 2 / 4, i.e. 5.5–7.6% below
    N*.
  - NoRefresh: 10.09 / 10.28 / 10.28, i.e. 0.1% below N* at `k` = 2, 4 and
    2.0% at `k` = 1, as in the synthetic §23 (10.31 vs 10.5).
  - The residual gap is refresh: REFab blocks the rank for tRFC = 433 CK
    every tREFI.
- Case A:
  - Prediction min(16k, k·T_p/c) = 16k (the bus cap k·T_p/c = 19.2k is
    above 16k).
  - Simulation: 86.6% (refresh on) / 90.6% (NoRefresh).
  - The synthetic 16-Bank result is 89.7% productive. As there, the bus cap
    is soft: bus utilisation in the PuD phases is 0.72. Refresh adds about 4
    points.
- Time-based vs productive N_eff:
  - A: +3.7% (primitives stretched by bus contention, as in §22);
  - B: < 1%.

### 27.3 What the e2e result shows

- **Throughput.** Under B the PuD phases run at ≈ 9.6–9.8 active subarrays
  whatever `k` is. PuD-phase GFLOPS is flat (22.9 → 23.3), and SALP buys
  nothing. Under A PuD-phase throughput scales ~linearly with `k`
  (33 → 66 → 132 GFLOPS).
- **End to end, the effect is diluted** by the `k`-independent transfers and
  host time (2,576 µs of the step for (2,2)):
  - A step falls 4.60 → 3.08 ms;
  - B stays at 5.45–5.51 ms;
  - at `k = 4`, B is 1.77x slower than A;
  - whole-step U is only 14–38% even in A.
  - Neither case beats the processor-only baseline (2.64 ms) at this load.
- **Peak power.**
  - B caps the PuD-phase tFAW peak at ≈ 326–361 mW/chip at every `k`, close
    to the IDD7 envelope (313.6). A reaches 1,139 mW/chip at `k = 4`
    (3.6x IDD7).
  - At `k = 1` B barely lowers the peak (332 → 326), as in §23.2: it limits
    the rate, not the four-primitive burst.
  - The whole-step peak under B (and under A at `k = 1`) is set by the
    transfer phases (590 mW/chip; WR/RD with I/O), not by PuD.

**Where e2e differs from the synthetic prediction, and why.**
- (1) **Refresh**: −4 points of U in A, and −5% of N_eff in B (synthetic
  was NoRefresh).
- (2) **Transfers sharing the bus**: none inside PuD phases (phases are
  serial in this plan); their effect is dilution of step-level metrics, and
  their ACTs set the step peak.
- (3) **Primitive mix**: Score = Context here, and T_p = 66.9 CK vs 68.3
  for the synthetic `score` program (a different (d,u) row-set). N* is
  10.29, not 10.5.
- (4) The first PuD Request of each Bank issues a PREpb closing the row the
  preceding WR phase left open. This is not a primitive and is excluded
  from the primitive intervals.

**Limits.**
- DDR4-2400R 8Gb x8, 1,024-row subarrays (64 per Bank); the 512-row
  geometry is out of scope.
- Refresh on (NoRefresh sensitivity given).
- Lockstep `k`-subarray commands assumed legal.
- No measured current: peaks are from the IDD-based spreading model (E §6).
- `k`-energy rule is an assumption (linear reference, primary in
  parentheses).
- One channel simulated, system = x C_sys.
- Case B charges each primitive at its first command (§26).
- Host model is the calibrated phase5-3 model.

### 27.4 KV capacity check

All layers resident, PuD layout of this worktree's 1,024-row DDR4 profile.

**Inputs.**
- Layer count: 32 for `gpt3-6.7b`. This is from Brown et al. 2020, Table
  2.1 (an external fact; the repo's `shapes.py` has no layer count).
- `shapes.py`: H_kv = 32, d_head = 128, L = 2,048, C_sys = 8 (one DIMM, one
  rank per channel).
- Layout code (`layout.py`, `du_geometry`):
  - row = 65,536 bitlines;
  - one subarray = 1,024 rows = **8 MiB**;
  - 16 Banks x 64 subarrays = **1,024 subarrays = 8 GiB per DIMM**.

**Per-request payload.**
- KV per request = 32 layers x 4,096 x 2,048 x 2 (K and V, FP8) =
  **512 MiB**.
- B = 128 is therefore 64 GiB, equal to the raw capacity of all 8 DIMMs.

| (d,u) | columns / instance | instances / subarray | KV per subarray (of 8 MiB) | instances / DIMM | system (x 8) | B_max (all layers) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| (8,4), (4,8) | 8,192 | 8 | 4 MiB (50%) | 8,192 | 65,536 | **64** |
| (2,2), (4,1) | 65,536 | 1 | 0.5 MiB (6.25%) | 1,024 | 8,192 | **8** |

- Rows used per subarray: 744 at d·u = 32 (168 / 184 at d·u = 4). The rest
  of the 8 MiB holds inputs, partial sums, constants, temporaries or
  nothing.
- A request needs 32 x 32 = 1,024 instances. So B_max = 2·d·u in general.
- **Consequences for the runs:**
  - The bank-filling runs exceed KV capacity:
    - (8,4)/(4,8) at B = 128 by 2x;
    - (2,2)/(4,1) at F4 (B = 16) also by 2x.
  - They are valid only as a one-layer mechanism study, with each channel
    holding one layer's slice.
  - B = 64 at d·u = 32 is the largest capacity-consistent batch, and only if
    nothing else shares the DIMMs.

### 27.5 Slide layouts (8,4) and (4,8): bank-filling load, B = 128 (exceeds KV capacity, §27.4)

**Workload.**
- `gpt3-6.7b` with B = 128 (load `B128`): 128 x 32 / 8 = **512 instances
  per channel**. That is 32x the slide's B = 4. It was chosen to fill
  16 Banks x 4 subarrays, not as a realistic batch.
- An instance has 8,192 columns, so 8 instances per row-set at `k = 1`.
- 64 full row-sets, asserted for every run:
  - 16 Banks;
  - 4 sequential row-sets per Bank at `k = 1`;
  - 2 lockstep pairs at `k = 2`;
  - 1 lockstep quad at `k = 4`.
- Row budget: 744 of 1,024 rows.
- Score and Context both use the named (d,u). FP8 E4M3, L0, refresh on.
- Same FLOPs at every `k` (1.07 GFLOP per channel).

**Runs and baseline.**
- No reduction was needed. Each simulation took ≤ 3 min wall time at
  ≤ 2.2 GB RSS. The trace-based analysis took ≤ 10.5 min at ≤ 10.7 GB per
  run.
- Processor-only baseline: **17,181 µs**.

Columns as in §27.1. Power is per chip, linear rule (primary in
parentheses), PuD phases, tFAW window. IDD7 per chip = 313.6 mW.

**(8,4), B = 128:**

| `k` | Case | PuD-phase GFLOPS (sys) | sub-prim/µs | step µs | e2e GFLOPS (sys) | PuD tFAW peak mW/chip | step tFAW peak mW/chip | avg active subarrays (time) | U | U step | tFAW part |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | A | 22.3 (178) | 252 | 30,586 | 17.6 (140) | 339 (339) | 550 | 14.00 (14.45) | 87.5% | 68.9% | – |
| 1 | B | 15.2 (122) | 172 | 41,785 | 12.8 (103) | 326 (326) | 550 | 9.56 (9.64) | 59.7% | 50.5% | 27.8% |
| 2 | A | 44.5 (356) | 503 | 18,564 | 28.9 (231) | 616 (482) | 616 | 27.95 (28.88) | 87.3% | 56.8% | – |
| 2 | B | 15.5 (124) | 175 | 41,214 | 13.0 (104) | 375 (306) | 550 | 9.72 (9.72) | 30.4% | 25.6% | 57.0% |
| 4 | A | 88.6 (709) | 1,003 | 12,550 | 42.8 (342) | 1,164 (764) | 1,164 | 55.71 (57.67) | 87.0% | 42.0% | – |
| 4 | B | 15.5 (124) | 175 | 41,170 | 13.0 (104) | 349 (306) | 550 | 9.73 (9.73) | 15.2% | 12.8% | 71.8% |

- Phases (µs):
  - Score + Context, A: 24,093 / 12,071 / 6,057; B: 35,292 / 34,721 /
    34,677.
  - Write 3,699; readback 1,841; host accumulation 320; other host 633.
- Speed-up vs processor-only: A 0.56 / 0.93 / 1.37; B 0.41 / 0.42 / 0.42.

**(4,8), B = 128:**

| `k` | Case | PuD-phase GFLOPS (sys) | sub-prim/µs | step µs | e2e GFLOPS (sys) | PuD tFAW peak mW/chip | step tFAW peak mW/chip | avg active subarrays (time) | U | U step | tFAW part |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | A | 25.1 (201) | 252 | 28,240 | 19.0 (152) | 339 (339) | 550 | 14.00 (14.44) | 87.5% | 66.3% | – |
| 1 | B | 17.1 (137) | 172 | 38,158 | 14.1 (113) | 326 (326) | 550 | 9.57 (9.65) | 59.8% | 49.1% | 27.7% |
| 2 | A | 49.9 (399) | 501 | 17,575 | 30.6 (244) | 618 (483) | 618 | 27.87 (28.84) | 87.1% | 53.3% | – |
| 2 | B | 17.4 (139) | 175 | 37,649 | 14.3 (114) | 368 (306) | 550 | 9.72 (9.73) | 30.4% | 24.9% | 56.7% |
| 4 | A | 99.8 (798) | 1,002 | 12,200 | 44.0 (352) | 1,175 (771) | 1,175 | 55.72 (57.67) | 87.1% | 38.4% | – |
| 4 | B | 17.4 (140) | 175 | 37,608 | 14.3 (114) | 349 (306) | 550 | 9.74 (9.74) | 15.2% | 12.5% | 71.9% |

- Phases (µs):
  - Score + Context, A: 21,420 / 10,755 / 5,380; B: 31,337 / 30,829 /
    30,788.
  - Write 1,854; readback 3,682; host accumulation 652; other host 633.
- Speed-up: A 0.61 / 0.98 / 1.41; B 0.45 / 0.46 / 0.46.

**Other peaks and averages per chip** (both layouts within ±5 mW unless
noted; linear, primary in parentheses).

PuD phases:
- tRC: A 320 / 579 (454) / 1,098 (723); B 316 / 349 (306) / 348 (306).
- 1 µs: A 292 / 517 (407) / 975 (645); B 260 / 269 (241) / 287 (238).
- Dynamic-only tFAW: A 271 / 542 / 1,080; B 258 / 300 / 276.

Whole step:
- Peaks: tFAW 550 / 617 / 1,170 (A) and 550 (B) mW/chip.
- Per DIMM, linear, tFAW: A 4,397 / 4,935 / 9,350 mW; B 4,397 mW.
- Average:
  - (8,4): A 296 / 441 (378) / 618 (479); B 238 / 242 (214) / 243 (200).
  - (4,8): A 293 / 427 (368) / 583 (456); B 237 / 241 (214) / 242 (201).
- Average over PuD phases: A 273 / 474 (378) / 874 (585); B 212 / 216 (182) /
  217 (167).

**Closed form.**
- Isolated T_p = 66.7 CK (8,4) / 66.8 CK (4,8); c = 3.45 / 3.46 commands per
  primitive; **N\* = 10.26 / 10.27**.
- Case B: 9.56–9.74, i.e. 5.5% (`k` = 2, 4) to 7.3% (`k` = 1) below N\*,
  the same refresh gap as (2,2).
- Case A: the bus cap is 19.3·k, so the prediction is 16k. The simulation
  reaches 87.0–87.5%, with bus utilisation 0.72.
- Score and Context have identical programs again (47,444 primitives per
  row-set for (8,4); 42,120 for (4,8)).

### 27.6 Capacity-consistent variant: B = B_max = 64 (256 instances per channel, 32 row-sets)

**Layout** (asserted; all row-sets full):
- `k = 1`: 16 Banks x 2 sequential row-sets;
- `k = 2`: 16 Banks x 1 lockstep pair;
- `k = 4`: **8 Banks** x 1 lockstep quad (BLP = 16 cannot be held).

**Utilisation** is given against the active-Bank maximum, (active Banks)·k,
and in brackets against 16·k. Same FLOPs at every `k`
(0.537 GFLOP per channel). Baseline: **8,871 µs**.

**(8,4), B = 64:**

| `k` | active Banks | Case | PuD-phase GFLOPS (sys) | sub-prim/µs | step µs | e2e GFLOPS (sys) | PuD tFAW peak mW/chip | step tFAW peak mW/chip | avg active subarrays (time) | U [vs 16k] | U step [vs 16k] |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 16 | A | 22.2 (178) | 252 | 15,591 | 17.2 (138) | 339 (339) | 550 | 13.98 (14.44) | 87.4% [87.4%] | 67.6% [67.6%] |
| 1 | 16 | B | 15.2 (122) | 172 | 21,177 | 12.7 (101) | 326 (326) | 550 | 9.56 (9.64) | 59.7% [59.7%] | 49.8% [49.8%] |
| 2 | 16 | A | 44.4 (355) | 502 | 9,574 | 28.0 (224) | 616 (482) | 616 | 27.89 (28.85) | 87.2% [87.2%] | 55.1% [55.1%] |
| 2 | 16 | B | 15.5 (124) | 175 | 20,888 | 12.9 (103) | 374 (306) | 550 | 9.72 (9.72) | 30.4% [30.4%] | 25.2% [25.2%] |
| 4 | 8 | A | 48.0 (384) | 543 | 9,120 | 29.4 (235) | 746 (497) | 746 | 30.16 (30.27) | 94.3% [47.1%] | 57.8% [28.9%] |
| 4 | 8 | B | 15.5 (124) | 175 | 20,866 | 12.9 (103) | 375 (306) | 537 | 9.73 (9.73) | 30.4% [15.2%] | 25.3% [12.6%] |

**(4,8), B = 64:**

| `k` | active Banks | Case | PuD-phase GFLOPS (sys) | sub-prim/µs | step µs | e2e GFLOPS (sys) | PuD tFAW peak mW/chip | step tFAW peak mW/chip | avg active subarrays (time) | U [vs 16k] | U step [vs 16k] |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 16 | A | 25.0 (200) | 251 | 14,423 | 18.6 (149) | 337 (337) | 550 | 13.96 (14.43) | 87.3% [87.3%] | 64.9% [64.9%] |
| 1 | 16 | B | 17.1 (137) | 172 | 19,360 | 13.9 (111) | 325 (325) | 550 | 9.57 (9.64) | 59.8% [59.8%] | 48.4% [48.4%] |
| 2 | 16 | A | 49.8 (399) | 501 | 9,075 | 29.6 (237) | 613 (480) | 613 | 27.83 (28.82) | 87.0% [87.0%] | 51.6% [51.6%] |
| 2 | 16 | B | 17.4 (139) | 175 | 19,103 | 14.1 (112) | 370 (306) | 550 | 9.72 (9.73) | 30.4% [30.4%] | 24.5% [24.5%] |
| 4 | 8 | A | 54.0 (432) | 542 | 8,660 | 31.0 (248) | 739 (492) | 739 | 30.16 (30.28) | 94.2% [47.1%] | 54.1% [27.0%] |
| 4 | 8 | B | 17.4 (140) | 175 | 19,084 | 14.1 (113) | 375 (306) | 537 | 9.74 (9.74) | 30.4% [15.2%] | 24.5% [12.3%] |

**tFAW-attributable under-utilisation (U_A − U_B):**
- 27.7% / 56.8% at `k` = 1, 2 for both layouts.
- At `k = 4`: 63.8% against 8·4.

**Speed-up vs processor-only:**
- A: 0.57 / 0.93 / 0.97 (8,4) and 0.62 / 0.98 / 1.02 (4,8).
- B: 0.42–0.46.

**Phases (µs).**
- (8,4): PuD (Score + Context), A 12,065 / 6,048 / 5,593; B ≈ 17,340–17,650.
  Write 1,850, readback 920, host accumulation 160, other host 596.
- (4,8): PuD, A 10,733 / 5,385 / 4,970; B ≈ 15,390–15,670. Write 928,
  readback 1,841, host accumulation 326, other host 596.

**Peaks at `k = 4`, 8 Banks, PuD phases, per chip.**
- A: tRC 672 (451); 1 µs 554 (377).
- B: tRC 348 (306); 1 µs 270 (228).

### 27.7 What differs from (2,2)

- **PuD-phase mechanism is unchanged.**
  - The programs have the same mix (T_p ≈ 66.7 CK, N\* ≈ 10.27). Active
    subarrays are the same to < 1%: A ≈ 0.87·16k, B ≈ 9.6–9.7.
  - PuD-phase tFAW peaks are the same: B 326–375; A 339 / 616 / 1,170
    mW/chip.
  - The slide layouts' PuD-phase GFLOPS is lower, because the arithmetic per
    primitive differs: about 15–17 GFLOPS in B, against 23 for (2,2).
- **The step is PuD-dominated.**
  - At d·u = 32 each row-set runs 42–47 k primitives per program, against
    3.9 k for (2,2).
  - PuD is 76–79% (A, `k = 1`) to 44–48% (A, `k = 4`) of the step,
    against 44% / 16% for (2,2).
  - So the tFAW effect reaches the end-to-end result almost undiluted:
    - B is 3.1–3.3x slower than A at `k = 4` (1.77x for (2,2));
    - whole-step U is 38–69% in A.
  - Only Case A at `k = 4` beats the processor-only baseline: 1.37x /
    1.41x at B = 128, and 1.02x for (4,8) at B = 64. B never does.
- **B = 64 (capacity-consistent).**
  - `k = 4` can keep only 8 Banks busy. A then loses the bus contention
    (U = 94% of 8·4, bus utilisation 0.39) but has half the provisioned
    subarrays. So `k = 4` gains only 8% in PuD-phase time (5% in step time)
    over `k = 2` in A.
  - B is unchanged at ≈ 9.7 active subarrays. This equals 30% of 8·4,
    since the tFAW cap does not depend on Bank count once Banks·k ≥ N\*.
- **Not run for the slide layouts:** NoRefresh sensitivity (the refresh gap
  is inferred from (2,2), §27.2).

## 28. Power over time, and what finer timing of activations could buy

**Direct answers.**

**(i) If the constraint is the tFAW count rule** (≤ 4 subarray-primitive
starts per rolling tFAW):
- Re-timing **cannot add throughput**. The sustained rate is fixed at 4
  starts per 26 CK, i.e. N\* = 4·T_p/tFAW ≈ 10.2 active subarrays,
  whatever the start pattern.
- Evenly spaced starts only flatten the profile, and only slightly:
  - `k = 1`: tFAW-window peak −4%, 1-cycle peak −6% (at −3%
    throughput);
  - `k = 2`: −2% / −2%;
  - `k = 4`: 0%. A weight-4 start fills the window, so the ledger already
    spaces quads one per tFAW.

**(ii) If the constraint is a power cap** (tFAW-window power per chip ≤ cap,
ideal staggering):
- Bound: P_base + N·p_sub ≤ P_cap, with P_base = 67.7 mW/chip and
  p_sub = 13.7–14.2 mW per active subarray (linear rule).
- At the IDD7 line (313.6 mW/chip) this allows **N ≈ 17.4–17.9**
  (linear) or 23–27 (primary, `k` = 2, 4) active subarrays, against 9.6–9.7
  for Case B.
- An offline greedy power-cap scheduler reaches 14.3 / 14.6 / 15.0 (linear)
  and 14.3 / 19.7 / 23.2 (primary) at `k` = 1 / 2 / 4. That is +45–54%
  (linear) and up to +140% (primary, `k = 4`) over the count rule.
- In PuD-phase GFLOPS, (4,8): about **25.6 / 26.1 / 26.8 against 17.1–17.4**
  (linear).
- So under a power cap, finer staggering does buy throughput at the same
  peak. Under the count rule it does not.
- Which constraint is the real one (a count, a short-window power, or an
  instantaneous current limit) is exactly what no available source
  measures (§17).

### 28.1 Power versus time (Part 1)

**Method.**
- Runs: (4,8), B = 128 and B = 64, Case A / B, `k` = 1, 2, 4, 16 Banks.
- Each run was re-simulated with the command recorder and reconstructed
  offline per cycle (`windows.reconstruct`, validated against the plugin's
  peaks). The new `split` option separates PuD energy into wordline raise
  (`ACT_PUD`, `ACT_PUD_OC`), sensing activation (`ACT_PUD_S`,
  `ACT_PUD_S_OC`), `N` and precharge.
- **The per-cycle shape is the model's uniform spreading of each command's
  energy over its interval (E §6), not a measured current waveform.**
- Linear `k` rule unless marked; per chip = DIMM ÷ 8.

**Figures.**
- `fig/power-time-zoom-4x8.{svg,png}` and
  `fig/power-time-zoom-4x8-B64.{svg,png}`: a refresh-free 1 µs stretch of
  the Score PuD phase, starting at mid-phase. Shows 1-cycle stacked
  components, the tFAW moving average, the IDD7 line ("Max. operating power
  (IDD7)") and primitive starts.
- `fig/power-time-step-4x8.{svg,png}` and
  `fig/power-time-step-4x8-B64.{svg,png}`: the whole step as 1 µs block
  means, stacked components, phases labelled.
- Data: `data/power-time-stats.csv`.

**What the figures show.**
- Case A `k = 2`: a strongly periodic pattern with a period of about 55–60 ns,
  about one primitive duration. The 16 Banks fall
  into lockstep, so their sensing and precharge phases coincide.
- Case B: a flat band around 200–250 mW/chip.
- In the whole step, the write and readback phases reach 410–460 mW/chip on
  a 1 µs mean, above the IDD7 line. This is I/O-dominated (11.3 pJ/bit
  model constant) and the same in A and B.

**Burstiness of the PuD phases**, B = 128, mW per chip, linear rule (primary
in parentheses where different). The last two columns are the fraction of
tFAW windows below 50% / 80% of the peak window.

| `k` | Case | mean | tFAW-window peak | 1-cycle peak | peak/mean (tFAW, 1-cycle) | < 50% / < 80% of peak |
| ---: | --- | ---: | ---: | ---: | --- | --- |
| 1 | A | 273 | 339 | 424 | 1.24, 1.55 | 0.3% / 45% |
| 1 | B | 212 | 326 | 378 | 1.54, 1.79 | 0.7% / 95% |
| 2 | A | 473 (377) | 618 (483) | 774 (600) | 1.31, 1.64 | 5.1% / 59% |
| 2 | B | 216 (183) | 368 (306) | 464 (366) | 1.70, 2.14 | 1.9% / 95% |
| 4 | A | 874 (585) | 1,175 (771) | 1,459 (946) | 1.34, 1.67 | 5.1% / 64% |
| 4 | B | 217 (167) | 349 (306) | 401 (362) | 1.61, 1.84 | 0.7% / 92% |

- B = 64 is the same within 2%, except at `k = 4`, where only 8 Banks are
  active: A mean 509 (352), peak 738 (492).
- Case B is not "bursty" in the sense of idle gaps: < 2% of windows are
  below half the peak.
- But its peak is rare. 92–95% of windows are below 80% of the peak, and
  the peak/mean ratio is 1.5–1.7 (A: 1.2–1.3).
- So under the count rule the headline tFAW peak is set by occasional
  coincidences, about 50–70% above the mean, not by the typical window.

### 28.2 Re-timing under the count rule (i)

**Method (offline).**
- Segment: per Bank, primitives 300–1,499 of the Score phase of the Case B
  trace (19,200 primitives).
- Each primitive keeps its simulated command offsets and energy (template,
  including the SALP background extra).
- Re-timed with:
  - Banks serial (next start ≥ previous PRE + tRP);
  - one command per cycle on the bus;
  - refresh ignored;
  - event-driven greedy, trying ready Banks in simulated order.
- Schedules:
  - `asap`: the count rule as in Case B (weight-`k` start if live weight
    + `k` ≤ 4);
  - `even`: the same plus consecutive starts ≥ `k`·tFAW/4 apart.
- The seam cannot express spacing = tFAW/4. Its `-rrd` variants space by
  tRRD_S/L = 4/6 CK, and only between different Banks. So this comparison
  is **offline**.
- `data/power-time-retime.csv`.

| `k` | schedule | N (active subarrays) | tFAW-window peak mW/chip | 1-cycle peak | mean |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | as simulated (with refresh stalls) | 9.48 | 326 | 371 | 198 |
| 1 | asap (count rule) | 9.87 | 293 | 333 | 203 |
| 1 | even (count rule) | 9.56 | 280 | 312 | 199 |
| 2 | asap | 10.08 | 348 | 405 | 209 |
| 2 | even | 10.09 | 342 | 397 | 209 |
| 4 | asap = even | 10.11 | 349 | 383 | 211 |

- Re-timing cannot exceed the count-rule bound 4·T_p/tFAW = 10.2 (T_p =
  65.8–66.2 CK here): asap reaches 97–99% of it.
- Why even spacing gains so little:
  - A primitive lasts about 66 CK ≈ 2.5 tFAW, so about 10 primitives
    overlap at any time and their internal sensing/`N`/precharge
    sub-phases set the short-window peak.
  - Spacing starts does not separate those sub-phases.
  - At `k = 4` the rule already allows exactly one start per tFAW.
- As simulated, Case B's peak (326 at `k = 1`) is 11% above the
  refresh-free asap schedule (293). The extra appears around refresh,
  where Banks resume together.

### 28.3 Power cap (ii): bound, offline scheduler, mechanisms

**Bound under ideal staggering** (tFAW-window power constant at its
average).
- P_cap ≥ P_base + N·p_sub, with:
  - P_base = P_ACT_STBY = 67.7 mW/chip; refresh, about 12 mW/chip on
    average in PuD phases, is excluded;
  - p_sub = (energy per subarray-primitive) ÷ T_p, measured from the
    segment's templates, including the SALP background extra.
- Energy per subarray-primitive, nJ per DIMM:
  - linear: 6.06 / 6.16 / 6.21 at `k` = 1 / 2 / 4;
  - primary: 6.06 / 4.66 / 3.95.
- p_sub: linear 13.7 / 14.1 / 14.2 mW/chip; primary 13.7 / 10.6 / 9.0.

**Offline power-cap scheduler.**
- Same segment and constraints as §28.2, without the count rule.
- Every rolling tFAW window's energy ≤ cap (greedy; feasibility checked
  against the per-cycle energy array).
- Caps: IDD7 (313.6 mW/chip) and Case B's own (asap) peak at that `k`.

| `k` | cap | rule | N bound | N scheduler | U vs 16·k | PuD-phase GFLOPS (4,8) | vs Case B (9.6–9.7; 17.1–17.4 GFLOPS) | vs Case A (14.0 / 27.9 / 55.7; 25.1 / 49.9 / 99.8 GFLOPS) |
| ---: | --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| 1 | IDD7 | both | 17.9 (> 16 provisioned) | 14.3 | 89% | 25.6 | +50% | = A (A's mean 273 < cap) |
| 2 | IDD7 | linear | 17.5 | 14.6 | 46% | 26.1 | +50% | 52% of A |
| 2 | IDD7 | primary | 23.2 | 19.7 | 62% | 35.2 | +102% | 71% of A |
| 4 | IDD7 | linear | 17.4 | 15.0 | 23% | 26.8 | +54% | 27% of A |
| 4 | IDD7 | primary | 27.3 | 23.2 | 36% | 41.5 | +138% | 42% of A |
| 1 | B's peak (293) | both | 16.4 | 13.8 | 86% | 24.6 | +44% | 98% of A |
| 2 | B's peak (348 lin. / 280 prim.) | lin. / prim. | 20.0 / 20.0 | 16.7 / 16.7 | 52% | 29.9 | +72% | 60% of A |
| 4 | B's peak (349 lin. / 247 prim.) | lin. / prim. | 19.9 / 19.9 | 16.8 / 16.8 | 26% | 30.1 | +73% | 30% of A |

- GFLOPS = Case B's PuD-phase GFLOPS x N / N_B (same programs).
- Refresh would lower all re-timed values by about 5% (§27.2).
- The scheduler reaches 82–86% of the bound. The rest is lost to the
  command bus (≈ 0.75 commands/CK at N ≈ 14–15), Bank seriality and
  greedy packing.
- **A JEDEC-equivalent cap** (the tFAW envelope, 4·E per tFAW + P_ACT_STBY
  = 172.5 mW/chip) allows only N = 7.4–7.6 (linear) or 7.6–11.6
  (primary). That is less than the count rule's 10.2: a PuD primitive costs
  1.3 full-ACT energies (linear) and lasts 2.5 tFAW.

**Where Case A already sits at or under the IDD7 cap** (synthetic §23 grid,
Score, linear rule):
- As simulated (tFAW-window peak ≤ 313.6): Banks·k ≤ 8.
  - 2x4: 255 mW/chip; 4x2: 253; 8x1: 229.
  - 4x4 (442), 8x2 (393) and 16x1 (335) exceed it.
- With ideal staggering (mean ≤ cap): Banks·k ≤ 16 (4x4: 295, 8x2: 296,
  16x1: 271).
- Primary rule: 4x4 (305) and 8x2 (313) are under the cap as simulated.
- In the e2e runs Case A's PuD-phase mean is 273 / 473 / 874 mW/chip at
  `k` = 1 / 2 / 4. So only `k = 1` fits under IDD7 by staggering alone.

**Mechanisms that could realise the power-cap rate, and what each needs.**
1. **Stagger primitive starts across Banks** (what the offline scheduler
   does).
   - Needs a controller admission rule on a rolling energy (or token)
     budget instead of a start count. The `token` ledger is the nearest
     existing seam, but it charges per command and quantises per window
     (§23.3).
   - Gains +45–55% (linear) at `k` ≥ 2, and lets `k = 1` run at Case A's
     rate.
2. **Time-offset activations of different subarrays in one Bank**
   (SALP/MASA style) instead of PAGE-style lockstep `k`.
   - This simulator executes one PuD Request per Bank at a time (§25), so it
     needs:
     - several in-flight PuD Requests per Bank on disjoint subarrays;
     - per-subarray state and timing;
     - row-buffer/global-bitline arbitration for movement.
   - The power benefit is only the de-coincidence of sensing onsets. At the
     same total rate the window energy is the same, so under a window-power
     cap it buys staggering within a Bank, not a higher bound.
   - It does remove the lockstep onset that a strict count reading forbids
     (§24).
3. **Interleave sub-phases** so that heavy sub-phases (sensing activation
   ≈ E_ACT; `N` 0.88·E) of different primitives do not coincide, while
   light ones (wordline raise 0.22·E; precharge) overlap.
   - This lowers the 1-cycle and sub-tFAW peaks. It does not raise the
     tFAW-window bound, which depends only on energy per window.
   - Needs sub-phase-aware issue: the scheduler would have to look inside
     primitives, which the controller already sequences (it issues each
     occurrence).
4. **Lower energy per primitive** raises the bound proportionally
   (N_max ∝ 1/p_sub). Examples: fewer sensing commands per operation, a
   cheaper `N`, or partial-row/mat activation as in Chatterjee.
   - The primary `k` rule already models a shared periphery. Its bound is
     +33% (`k = 2`) / +57% (`k = 4`) above linear at IDD7.

**Which answer depends on which assumption.**
- "No additional throughput, only a flatter profile" holds if the true limit
  is the tFAW count.
- "+45–55% (linear) / up to +140% (primary) at the same tFAW-window peak"
  holds if the limit is a short-window power cap at IDD7 or at Case B's own
  peak, with ideal or greedy staggering.
- If the limit is an instantaneous current (onset coincidence), only the
  1-cycle/sub-phase picture matters. There the power-cap scheduler's 1-cycle
  peaks (383–505 mW/chip) exceed Case B's (333–405).
- No available source measures which of these is the real limit (§17, §20).
- **Unverified / not modelled:**
  - The offline re-timing ignores refresh, and it ignores timing interactions
    between primitives of different Banks other than bus slots.
  - The energy templates are the plugin's uniform-spreading model.
