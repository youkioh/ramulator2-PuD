# e2e result data

Provenance: every CSV here (except `calibration_*.csv`, `capacity.csv`) and
every figure in `../fig/` is from `MODEL_VERSION attacc-1` — PuDEnergy
default `n_energy_fraction = 0.88` (decision
`docs/pud/decisions/pud-energy-power-model.md` §2) and the AttAcc-following
host model (decision `docs/pud/decisions/pud-e2e-attention-host-model.md` §5).

Files: one CSV per sweep series (`sweep.py`); `calibration_*.csv` (simulator
streaming/primitive calibrations, no host model) from `calibrate.py`;
`capacity.csv` (capacity model) from `capacity_report.py`.
Report: `docs/pud/references/investigations/2026-11-20-e2e-attention-energy-results.md`.
