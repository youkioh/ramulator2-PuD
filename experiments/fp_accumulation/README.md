# FP accumulation investigation scripts

These are the prototype scripts behind
[`docs/pud/references/investigations/pud-fp-accumulation-kulisch-investigation.md`](../../docs/pud/references/investigations/pud-fp-accumulation-kulisch-investigation.md).

- They are exploration code, not project implementation.
- They reuse the repository's operation generator, GEMV generator and
  Ramulator Python bindings, but they change neither.
- The masked primitives (`LDM`, `LDMN`, `MCOPY`) are hypothetical. They reach
  Ramulator only as timing stand-ins: RowCopy and NOT_COPY.

## Running

1. Build Ramulator with its Python bindings (see the top-level README), so
   that `python/ramulator/` is importable.
2. Run any script directly, for example
   `python3 experiments/fp_accumulation/masked_fpadd.py`.
   - `_paths.py` sets `sys.path`, so the working directory does not matter.
   - Generated traces and results go to `build/fp_accumulation/`, which git
     ignores. Set `FPACC_OUT` to use another directory.

## Scripts by investigation section

| Section | Scripts |
|---|---|
| 1.3 Current FP ADD cost | `sim_fp_add.py` (Ramulator), `fp_add_breakdown.py` |
| 2 O1–O3 | `pred_opt.py`, `pred_opt_window.py` |
| 3 Restructured dataflow, no new hardware | `masked_split.py` |
| 4.4 Masked-write FP ADD | `masked_mux_est.py` (select-only estimate), `masked_fpadd.py` |
| 5 Original Kulisch proposal | `kulisch_func.py`, `kulisch_cost.py`, `kulisch_hoist.py` |
| 6 E2M1 | `e2m1_feasibility.py` |
| 7–8 Convert-once Kulisch | `kulisch_tree.py`, `kulisch_gemv.py` |
| 9 LNS (LogFlex) | `lns_pud.py` |
| 10 Hypothetical circuit changes | `kulisch_hw.py` |
| 11 Tree GEMV with improved ADD | `masked_gemv.py` |
| 12 Column-internal accumulation | `colacc_gemv.py`, `colacc_k.py`, `kulisch_masked.py`, `chip_test.py`, `seq_acc.py` |
| 13 CPU/GPU estimate | `ridge.py` (assumptions at the top of the file) |

## Copy optimization

`pred_opt.copy_opt` renames dead copies non-transitively. That is safe only
for traces that write each row once, such as the generated ADD and O1–O3.
Traces that rewrite rows, such as the no-hardware emulation in
`masked_split.py` and the no-hardware Kulisch step, must use
`pred_opt.copy_opt_fixed`. Scripts that report exactness check it on the
optimized trace.
