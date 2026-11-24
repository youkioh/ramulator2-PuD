# Phase-5 e2e result data

Provenance: every CSV here and every figure in `../fig/` is from
`MODEL_VERSION phase5-3` — PuDEnergy default `n_energy_fraction = 0.88`
(decision `docs/pud/decisions/pud-energy-power-model.md` §2) and the
calibrated host model (decision
`docs/pud/decisions/pud-e2e-attention-host-model.md` §10 "Host-compute
calibration"; `[M]` rates from `experiments/host_kernels/`). The series
`calibration-legacy` re-runs the phase-5 assumed host model
(`host_model.legacy_overrides`) with the same simulator and energy default.

Files: one CSV per sweep series (`sweep.py`); `breakeven.csv`,
`rate-axis.csv`, `breakeven-validation.csv` from `breakeven.py` (phase-additive
recomposition of the host phases); `calibration_*.csv` from `calibrate.py`.
Report: `docs/pud/references/investigations/2026-11-20-e2e-attention-energy-results.md`.
