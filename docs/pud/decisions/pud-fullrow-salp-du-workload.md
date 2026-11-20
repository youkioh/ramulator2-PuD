Status: Proposed

Question

How does the simulator represent circuit-change-free (full-row PRADA) GEMV/GEMM
for decode attention, PAGE-style same-offset multi-subarray activation, and
the October-deck d/u Score and Context layouts: hardware baseline and variant
labels, request representation, conflict and timing rules, placement, row
budget, arithmetic, and the host-visible transfer sets that the end-to-end
model consumes?

Decision

Provenance labels used below: **[U]** = core choice 1A selected by the user on
2026-11-20; **[P]** = delegated derived decision, proposed for the user's batch
review; **[A]** = default value that is a modeling assumption, configurable.

**1. Hardware baseline and variant labels**

- [U] The baseline is the PRADA command level (gap report C0 = a): `ACT_PUD`,
  `ACT_PUD_OC`, `ACT_PUD_S`, `ACT_PUD_S_OC`, `N`, `PREpb`, the five compute
  request types (RowCopy, MAJ3, MAJ5, NOT, NOT_COPY), and the Accepted PRADA
  timing. MIMDRAM mat selection, LC-MOV, and GB-MOV are not used on this path.
- [U] PAGE-style same-offset activation is a parameter `k` (subarrays opened by
  one command). `k = 1` is the no-circuit-change baseline.
- [P] Every result carries a variant label:
  `k1-prada` (k = 1); `k{2,4,8,16}-page-decoder` ("decoder-only change":
  PAGE top-mat-decoder enable logic); `k{32,64}-ideal` (only with the ideal
  flag, §3). Labels are part of every result record.
- [U/P] Full-row LC-MOV is excluded from the baseline. A separately flagged
  LC variant (gap C1 = c) is deferred and is not part of the current plan.

**2. Full-row-only rule** (PAGE D8, gap F7)

- Every request on this path uses the complete logical mat range
  (`MatRange{0, logical_mats-1}`, DDR4 `0 127`). The d/u generator asserts it.
  C++ validation enforces it for requests with `k > 1`.
- `MatRange`, `FULL_MAT`, mat-scoped conflicts, and all MIMDRAM paths remain
  unchanged for existing workloads.

**3. Subarray-set representation** (PAGE D1, D2, D3)

- D1: PAGE lockstep only. One request opens the same local rows in `k`
  subarrays of one Bank; each occurrence is one command. Classic SALP/MASA
  (independently addressed, time-overlapped per-subarray activations) is not
  modeled.
- `PuD::LayoutRegion` gains `int subarray_count = 1` (`k`). The set is
  `{s0, ..., s0+k-1}` with `s0 = subarray`. Validation requires: `k` is a power
  of two; `s0 % k == 0` (aligned, [P]: PAGE leaves alignment Unknown);
  `s0 + k <= subarrays_per_bank`; all operands share `(bank, s0, k)`; `k > 1`
  only for compute request types and the full mat range.
- Admission is gated by two controller parameters:
  `pud_subarray_set_max` (int, default `1`, which preserves existing behavior;
  permitted values 1, 2, 4, 8, 16) and `pud_subarray_set_ideal` (bool, default
  `false`; when `true` the cap becomes `subarrays_per_bank`, 64 for the DDR4
  profile, still a power of two). A request with `k` above the cap is rejected
  at ingress.
- `ResolvedRegion::cell_count` of a `k`-set region is `k` times the
  one-subarray value.
- D3: uniform same-offset activation only. PAGE's activation buffer and
  per-decoder `Addr_local`/`Addr_0` selection are not modeled. [U] Inputs (Q, S)
  are replicated by host writes into every subarray that uses them.
- Ordinary RD/WR still address one subarray row each.

**4. Conflict rule (set-based)**

- PuD requests in different Banks never conflict (unchanged).
- Same Bank: if `(s0, k)` are equal, the existing chip/mat-intersection rule
  applies; otherwise the requests conflict. This covers different, overlapping,
  and disjoint subarray sets, and is identical to the Accepted rule for
  `k = 1`.
- Ordinary commands versus live PuD contexts keep the Accepted Bank scope.

**5. Timing** (PAGE D4, D5)

- [U] A `k`-set occurrence has the same command identity, one-CK command-bus
  occupancy, and PRADA local timing edges as `k = 1` (PAGE's assumption).
- [P] Parameter `pud_salp_local_edge_penalty` (CK, integer >= 0, default 0
  [A]) is added to every invocation-local PuD timing edge of a request with
  `k > 1`. With 0 the timing is identical to `k = 1`.
- [U] PuD activations remain excluded from `tRRD`/`tFAW` for every `k`.
  Peak power is reported only, per
  [pud-energy-power-model](pud-energy-power-model.md).

**6. Reduction** (PAGE D7, gap §5.1)

- [U] No in-DRAM reduction across bitlines, subarrays, or Banks. Every
  partial-sum slot of every used column is read by the host, which completes
  the reduction.

**7. d/u layout family** (gap L1–L4, L6, L7, L10)

Notation: `b` = element bits (8 for every supported format); a *slot* is `b`
consecutive local rows of one bitline holding one element. A Score *instance*
is one (request, KV head): `Q[G,128] x K[128,L]`. A Context instance is
`S[G,L] x V[L,128]`. Write the generic GEMV as input length `n` and `m` dot
products: Score `n = 128, m = L`; Context `n = L, m = 128`.

- *Columns.* A tile is `u` dot products that share one input copy. A tile has
  `n/d` columns. Column `c` of a tile holds input elements `[c*d, (c+1)*d)` in
  `d` input slots and the same chunk of each of the tile's `u` vectors in `u*d`
  vector slots. Columns per instance: `N_col = (m/u)*(n/d) = 128*L/(d*u)`.
- *Constraints.* `d`, `u` are powers of two; `d | n`, `u | m`;
  `d_s*u_s = d_c*u_c` so Score and Context of one instance share one column
  range. Default `(d_c, u_c) = (d_s, u_s)`. No tail handling: shapes with
  `L % d_c != 0` or `L % u_s != 0` are rejected.
- *Per query* `g = 0..G-1`, sequentially (L6, as O10 p.22): the host writes
  the query's input replica into the input slots of every column
  (`N_col*d = 128*L/u` bytes); PuD computes, for each tile slot `j in [0,u)`,
  `d` MUL and `d-1` ADD into partial-sum slot `PS[j]`; the host reads all `u`
  PS slots (`N_col*u = 128*L/d` bytes). The next query's input then overwrites
  the input slots.
- *Accumulation* (L3: serial, not tree): `MUL(in[0], v_j[0])` writes the first
  accumulator; for `i = 1..d-1`, `MUL(in[i], v_j[i]) -> P` then
  `ADD(acc, P) -> acc'`, where `acc` alternates between `PS[j]` and scratch `X`
  so that the last ADD writes `PS[j]` (for `d = 1` the MUL writes `PS[j]`).
  Inputs and outputs of one lowered operation are disjoint, as the lowering
  requires.
- *Lowering.* Each MUL/ADD is the existing lowered program of the run format
  (`tools/pud_operation_generator` `BUILDERS`) with an explicit
  `PhysicalRowLayout`. Temporary rows = max over the used programs'
  `additional_temporary_rows`, shared sequentially. Constant rows are the
  programs' constants, precolored and resident.
- *Row budget* (L3, L5). Per row-set: `rows = C + b*[(d_s + d_s*u_s + u_s) +
  (d_c + d_c*u_c + u_c) + 2] + T <= rows_per_subarray`, with `C` constant rows,
  the `+2` for slots `P` and `X`, and `T` lowering temporaries. The DDR4 profile
  keeps 1,024 rows/subarray (L5: 64 subarrays x 1,024 = 65,536 rows/bank, the
  8Gb x8 organization; O10's 512 is not adopted). Example, FP8 E4M3,
  `(4,8)` for both: `2 + 8*(44+44+2) + 22 = 744` rows. Infeasible `(d,u)` are
  rejected by the generator.
- *Local-row order* (fixed, identical in every subarray of a set): constants,
  temporaries, Score {input, vector, PS}, Context {input, vector, PS}, `P`, `X`.
- *Bitline enumeration* (L4). Within a row-set, global bitline index `beta`
  maps to subarray `s0 + beta div 65536` and in-row index
  `rho = beta mod 65536`, with `group = rho div 512`,
  `logical_mat = (rho mod 512) div 4`, `h = rho mod 4`, and column-in-mat from
  the profile's `group_position_to_column[group*4 + h]`. Every 512 consecutive
  `beta` are exactly one 64 B burst of one row (profile `bit_to_slot` and
  `burst_to_group` are identities), so a contiguous column range costs
  `bytes/64` bursts with no amplification.
- *Packing.* Instances occupy consecutive `beta`; a tile never straddles a
  subarray boundary (`n/d` divides 65,536 for every legal `d`).
- *Row-sets* (gap F9). The execution unit is `(bank, aligned k-subarray set)`
  with capacity `k*65536` columns. `R = ceil(n_inst*N_col / (k*65536))`.
  Row-set `r` uses Bank `r mod 16` and set index `r div 16`, i.e. subarrays
  `[(r div 16)*k, (r div 16 + 1)*k)`; columns fill row-sets in order. A
  configuration with `(r div 16 + 1)*k > 64` is rejected. Row-sets of one Bank
  execute sequentially in one CHAIN.
- *KV append* (per decode step). New key `t = L-1` goes to tile `t div u_s`,
  vector slot `t mod u_s` (all `128/d_s` chunk columns). New value token `t`
  goes to the Context column chunk `t div d_c`, position `t mod d_c`, of every
  tile. Useful bytes: `128*b/8` per instance per tensor.
- L1: no separate horizontal "GEMM minus LC" baseline; feasible `d = 1`
  members of the family cover that end.
- L2: candidate `(d,u)` = all powers of two in `[1,128]` meeting the
  constraints and row budget. The named O10 points `(4,8)` and `(8,4)` are
  always simulated; other points are selected by the analytical predictor of
  [pud-e2e-attention-host-model](pud-e2e-attention-host-model.md).
- L10: no extra-temporary-row or multi-destination RowCopy policy; minimal
  coloring is kept.

**8. Arithmetic** (gap L8, L9)

- The Accepted "every visible result in the input format" rule is kept:
  partial sums are in the run format (FP8; INT8 low-8-bit wrap).
- [P] S uses the run format. For INT8 runs the host quantizes S with a
  per-row scale; only functional replay depends on it.
- The host accumulates partial sums in FP32 in ascending column order, then
  applies the `1/sqrt(128)` scale and softmax. Decode needs no causal mask.
  This order is the functional-replay reference.
- FP8 E4M3 is primary; INT8 and FP8 E5M2 are secondary. MXINT8 and scaled
  formats are out of scope.

**9. Workload shapes** (gap L11)

| Name | Variant | H_q | H_kv | G | d_model | d_head | L | B |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gpt3-6.7b` | MHA | 32 | 32 | 1 | 4096 | 128 | 2048 | 4 |
| `llama3.1-8b` | GQA | 32 | 8 | 4 | 4096 | 128 | 2048 | 16 |
| `llama3.1-70b` | GQA | 64 | 8 | 8 | 8192 | 128 | 2048 | 16 [A] |

The Llama 3.1 70B batch is not in the slides; 16 is an assumption.

**10. Residency and setup**

- The KV history (`L-1` tokens) and constant rows are resident in the layout
  at the start of the step and are not timed. Only per-step transfers
  (§7 KV append, query/S replicas, partial-sum readout) are timed, as defined
  in the e2e decision.

**11. Relation to Accepted decisions**

- This path is a third workload family beside the two MIMDRAM GEMV baselines
  and the shared-K GEMM of
  [pud-gemv-gemm-workload](pud-gemv-gemm-workload.md); it does not replace
  them and does not change their outputs. The Accepted no-SALP rules continue
  to govern every `k = 1` request and every existing path.

**12. Implementation notes / refinements** ([P], 2026-11-20; each is the option
most consistent with §1–§10)

*Substrate (Phase 1, controller and resolver):*

- Geometry vs. policy: `LocationResolver::resolve` rejects `k < 1` and
  `s0 + k > subarrays_per_bank` at construction (a region outside the Bank has
  no cells). Power of two, alignment, shared `(bank, s0, k)`, compute-only,
  full mat range, and the cap are checked at controller ingress
  (`validate_pud_placement`, `subarray_set_cap` argument; default 1).
- Cell enumeration of a `k`-set region is subarray-major: index `i` maps to
  subarray `s0 + i div n1` and the `k = 1` cell `i mod n1` (`n1` = one-subarray
  cell count), matching the §7 bitline order.
- The penalty applies only to Request-local edges checked by
  `check_pud_local_timing` (every predecessor-to-next edge of the invocation);
  terminal recovery (`nRP`) and shared Channel timing are unchanged. For the
  adjacent-occurrence chain this adds `p * (sequence_length - 1)` CK
  (MAJ3: `66 + 3p`).
- With `pud_subarray_set_ideal = true` the cap is
  `rows_per_bank / rows_per_subarray` of the installed placement profile and
  `pud_subarray_set_max` is ignored. Both parameters and
  `pud_salp_local_edge_penalty` are parsed in `ControllerBase::init_base`
  (every controller); invalid values are rejected at construction.
- The command trace (CmdTraceRecorder) records the first subarray's row; `k`
  is read from `Request::pud_locations->operands[0].location.origin.subarray_count`.

*Generator (WU3.1/WU3.2, `tools/pud_du_generator/`):*

- *Meaning of `k`.* `k` widens one row-set to `k*65536` columns; columns,
  including those of a single instance, are split across the set's
  subarrays in `beta` order. A larger `k` therefore lets the same work use a
  smaller `(d,u)` (fewer sequential MUL/ADD per row-set) at the price of more
  partial sums (`128*L/d` per query and instance) read and added by the host.
  It is not replication of independent instances. Every layout reports
  `min_subarrays = ceil(total columns / 65536)`, `k_single_step` (smallest
  power-of-two `k` with at most one row-set per Bank), row-set count,
  sequential row-sets per Bank, partial-sum bytes, and host-add counts, for
  the joint `(d,u)` x `k` sweep.
- *Admitted `k`.* 1, 2, 4, 8, 16; 32 and 64 only with the ideal flag.
- *Bank context.* Flat Bank `f` (row-set `r mod 16`) is
  `(Channel 0, Rank 0, BankGroup f mod 4, Bank f div 4)`, so consecutive
  row-sets alternate Bank groups.
- *Column and slot order.* Instance column `col = t*(n/d) + c` (tile-major,
  chunk inner); vector slot `(j, i)` is slot index `j*d + i`; constant rows
  are the sorted constant names (`CONST_ONE`, `CONST_ZERO`).
- *Operand roles.* MUL A = input slot, B = vector slot; ADD A = accumulator,
  B = `P`. The Score and Context programs are one local-row stream each,
  shared by every row-set and query.
- *Context tiles.* `L/d_c` must divide 65,536 (tiles never straddle a
  subarray); rejected otherwise.
- *Transfer groups.* A group is (phase, operand, instance); its cells are the
  operand's slots x the instance's columns. In `ideal` mode it is charged
  `ceil(bytes/64)` bursts, placed as the first touched (row-set, Bank row,
  burst) triples in ascending order; `row_burst` charges every touched
  triple. When an instance's per-row column range is not burst-aligned (only
  toy shapes; never the three §9 shapes) the ideal placement of two
  instances can name the same burst; byte and burst totals stay exact.
- *Host number handling for functional replay.* Partial sums decode as INT8
  two's complement, or FP8 with exponent field 0 as signed zero, E4M3
  `S.1111.111` as NaN, E5M2 exponent 31 as inf/NaN. FP32 fold in ascending
  column order, then `1/sqrt(128)` and float32 softmax. S is encoded as the
  nearest of {0, positive normals} (ties to the smaller, saturating) for FP8,
  or with a per-row scale `max/127` and round-half-even for INT8.

*Integration (WU3.3):*

- *Arithmetic variant option.* `DuLayout(arith_variant=..., optimized_add=...)`
  selects the MUL/ADD programs. Default `"l0"` is the existing `BUILDERS`
  arithmetic (outputs unchanged). Any level of
  `tools/pud_operation_generator/fp8_corrected.py` `LEVELS` (e.g. `l3-ftz`)
  selects the opt-in corrected FP8 programs under their registry names
  (`fp8-e4m3-add-l3-ftz-opt`, `fp8-e4m3-mul-l3-ftz`; `optimized_add`
  default true), FP8 formats only. Row budget, temporaries, and request
  streams follow the selected programs. Functional replay uses the level's
  scalar reference (`corrected_reference_table`), and the host decodes
  partial sums as exact OFP8 (subnormals as values for gradual levels, as
  zero otherwise). The S encoding is unchanged. Every manifest records
  `arithmetic {variant, optimized_add, add, mul}`.

Rationale

- Full-row PRADA is the strongest reading of "no circuit change" that the
  current substrate supports without new circuits: a DDR4 rank broadcasts
  ACT/PRE to all chips, so anything narrower needs mat selection (gap §1.2).
- PAGE lockstep needs only decoder enable logic, matches the user's choice, and
  maps to one request with a set, whereas classic SALP/MASA needs per-subarray
  latches and a different conflict model (PAGE report §2.1). Rejected: MASA;
  FCDRAM two-neighbor only (partial coverage, SK hynix only).
- Aligned power-of-two sets keep sets either equal, nested, or disjoint and
  match PAGE's `mode` encoding. Unaligned sets were rejected because PAGE does
  not establish them and they add no evaluated capability.
- Set-equality conflicts keep every existing `k = 1` result identical and
  avoid implying SALP-2 independence between distinct requests in one Bank.
- A zero default penalty follows PAGE; the integer seam allows sensitivity
  runs without a new decision.
- The serial ping-pong accumulation needs only the two temporary slots that
  O10 p.20 budgets, and respects the lowering's disjoint input/output rule.
  A tree reduction was rejected because it needs more slots and gives no
  command reduction for full-row operations.
- Sequential queries with input rewrite follow O10 p.22 and the slide
  capacity formula. Keeping all `G` queries resident was rejected: it moves
  the same bytes, and only removes phase barriers at a row cost.
- Burst-major bitline enumeration makes the user's "no amplification" ideal
  hold by construction for every contiguous transfer, instead of as an
  accounting correction.
- Bank-first row-set assignment maximizes Bank parallelism; fill-first
  minimizes command count because full-row operations cost the same time
  regardless of fill.
- Keeping 1,024 rows/subarray avoids changing the frozen DDR4 profile, which
  would alter Accepted baselines; O10's 512 conflicts with 64 subarrays/bank
  for 8Gb x8 (gap L5).

Evidence

- PAGE mechanism, decoder change, and missing timing/power data:
  [PAGE investigation](../references/investigations/2026-11-20-page-same-offset-salp.md)
  §1.2–1.6, §2.1, §4 (current subarray representation and the conflict code
  path).
- d/u layouts, row budget, volumes, Context analog, and the code
  classification: [gap report](../references/investigations/2026-11-20-circuit-change-free-pud-gap.md)
  §2.1, §3, §5, §6, §7.
- Slide shapes and requirements:
  [slides report](../references/investigations/2026-11-20-e2e-attention-requirements-from-slides.md)
  §1.2, §4.
- Burst mapping: `src/ramulator/dram/pud_location_ddr4.cpp` profile (identity
  `burst_to_group`, `bit_to_slot`, `group_position_to_column`) and
  `LocationResolver::resolve`/`inverse`.
- O10 p.21 and p.23 data-movement tables (read from the deck's PDF text
  layer) are encoded cell by cell in `tools/pud_du_generator/test_du.py`.
- The `k`-set timing equality, aligned sets, and the 70B batch are project
  assumptions, not source facts.

Open issues

- No source gives timing or power for a `k`-subarray activation on DDR4;
  `pud_salp_local_edge_penalty` and the energy scaling stay assumptions.
- Whether PAGE requires `Addr_top` alignment is Unknown.
- The full-row LC-MOV variant (gap C1 = c) is deferred.
- PAGE's activation-buffer input broadcast (a second circuit change) is not
  modeled; if adopted later it changes the transfer sets.
- Burst-major enumeration is a modeled placement, not vendor wiring.
- No FP8 numerical accuracy is claimed for Score or Context. The existing
  FP8 ADD/MUL (`tools/pud_operation_generator/fp8.py`) has a documented
  restricted domain: normal inputs, and a normal output or exact
  cancellation. It has no zero or subnormal path (exponent field 0 is read
  as a normal at exponent 0), underflow and overflow wrap, and it truncates
  instead of rounding. Bit-serial and scalar reference agree exhaustively
  (256x256, 0 diffs), but attention data lie mostly outside the domain: in an
  E4M3 `L = 2048` attention-like run, 99% of softmax values encode to 0 and
  65% of reduction ADDs are out of domain (e.g. `ADD(0x84, 0x03) = 0xE8`,
  -64). Timing and energy are unaffected because traces are
  data-independent. The quoted costs (E4M3 ADD = 22 temporary rows / 1,331
  primitives) are for this simplified adder; a corrected adder costs more. A
  corrected, opt-in FP8 variant with a per-feature cost table is being built
  separately: `2026-11-20-fp8-corrected-arithmetic-cost.md` (investigation,
  to arrive on another branch).
- Row budget vs O10 p.20: the deck's `d(u+1) <= 58` (512 rows, one PS slot)
  differs from §7 (1,024 rows, `u` PS slots, Score and Context together). The
  deck's data-movement tables (p.21, p.23) are reproduced exactly as bytes;
  with default `(d_c,u_c) = (d_s,u_s)`, FP8 E4M3 `(1,32)` needs 1,080 rows and
  is feasible only with another Context pair (e.g. `(4,8)`).
