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
  - Whether ref. [27] (Mathew et al., MEMSYS 2017) supports the claim is
    Unverified.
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

**(b) Analytic envelope caps** (from the exempt grid; `data/envelope-caps.csv`):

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
