# Phase-5 e2e result data

**Note (2026-11-24): the CSVs here and the figures in `../fig/` were produced
with the old PuDEnergy default `n_energy_fraction = 0.504` (`MODEL_VERSION
phase5-1`).** The default is now 0.88 (decision
`docs/pud/decisions/pud-energy-power-model.md` §2). They have not been
regenerated; do not combine them with runs made at the new default without
labelling the setting.

Effect of 0.88, exact from the cached energy records: PuD dynamic energy
+1.6–3.2% (median +1.9%), DRAM total +0.06–2.4% (median +0.4%); latency,
throughput, bus, conventional/I/O/background/refresh/host energy unchanged;
peak power possibly changed only where a peak window holds `N` commands
(unchanged at the two re-simulated points). Details and the rerun recipe:
`docs/pud/references/investigations/2026-11-20-e2e-attention-energy-results.md`
(note at the top, and §11).
