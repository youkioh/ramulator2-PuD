# Host-kernel measurement

Implements the protocol of
[`2026-11-24-host-compute-measurement-methodology.md`](../../docs/pud/references/investigations/2026-11-24-host-compute-measurement-methodology.md)
§4 as amended by its independent review §6.4 (R1–R7 binding; §6 wins where it
disagrees with §4). The measured values are wired into the e2e host model
(`tools/pud_du_generator/host_model.py` `HOST_DEFAULTS`, label `[M]`) by
`derive_params.py`, checked by a unit test (decision H §10 "Host-compute
calibration"). Results, conditions and deviations: the report's section
"Measurement results" (§7, 128 instances per socket, 2026-11-24; §7.6, the
headline-size unit, 2026-11-26), `data/tables.md` and
`data/headline/tables.md`.

## Reproduce

```sh
ramulator2-venv/bin/python experiments/host_kernels/gen_inputs.py   # inputs/hist_*.txt (committed)
experiments/host_kernels/build.sh                                   # build/hk512, build/hk256 (+ build_info, disasm)
experiments/host_kernels/build/hk512 --cpus 0-31 --check /tmp/c512  # correctness dump (also hk256)
ramulator2-venv/bin/python experiments/host_kernels/check.py /tmp/c512
experiments/host_kernels/probe.sh > experiments/host_kernels/data/machine_probe.txt
python3 experiments/host_kernels/run.py --out experiments/host_kernels/data --launches 30
python3 experiments/host_kernels/analyze.py experiments/host_kernels/data
# headline-size unit (2026-11-26; its own data directory, same protocol and gate)
python3 experiments/host_kernels/run.py --out experiments/host_kernels/data/headline --units head512_t32 --launches 30 --max-attempts 250
python3 experiments/host_kernels/analyze.py experiments/host_kernels/data/headline
python3 experiments/host_kernels/derive_params.py                   # [M] parameters, peak check, headline check
```

The main data (`data/`) were taken with the binary of `data/build_info.txt`;
the headline unit (`data/headline/`) with the binary of
`data/headline/build_info.txt`. The two sources differ only in `hk.c`
outside the kernels (the `--check` list gained `(4,4)`, and the C_lo window
rule below); `disasm_summary.txt` of both builds is identical.

`run.py` waits for a quiet machine (gate below) and resumes an interrupted
data directory. `build/` is not committed; `build_info.txt` (compiler, flags,
source SHA-256) and `disasm_summary.txt` are copied to `data/`.

## Files

| File | Content |
| --- | --- |
| `simd.h` | 256/512-bit wrapper layer; every kernel is compiled from the same source at both widths |
| `kernels.h` | the kernels (decode, fold, softmax, VNNI/BF16 dot products, GFNI transpose) |
| `hk.c` | harness: pinned thread pool, timed dispatch, frequency probe, arenas, `--check` dump |
| `gen_inputs.py` | value histograms from the repository's functional-replay reference |
| `check.py` | NumPy reference comparison (R5) |
| `run.py` | protocol driver: units, launches, shuffling, load gate, launch log |
| `analyze.py` | pre-specified statistics → `data/summary.csv`, `data/tables.md` |
| `probe.sh` | machine probe |
| `data/samples.csv.xz` | every repetition of every launch (incl. warm-up and rejected launches) |
| `data/launches.csv` | per launch: unit, binary, CPUs, load before/after, gate values, accepted |
| `data/summary.csv`, `data/tables.md` | reported statistics |
| `data/check_hk512.txt`, `data/check_hk256.txt` | correctness results of the measured binaries |
| `data/machine_probe.txt`, `data/build_info.txt`, `data/disasm_summary.txt` | conditions |

## Protocol (fixed before the reported runs)

- **Socket and threads.** One thread per physical core, pinned
  (`pthread_setaffinity_np`): CPUs 0–31 are the 32 physical cores, 32–63 their
  SMT siblings (`topology/thread_siblings_list`); CCDs are 0–7, 8–15, 16–23,
  24–31 (L3 `shared_cpu_list`). Scaling units: 1 thread (CPU 0), 8 (one CCD),
  64 (SMT, N4).
- **Timed interval (R1).** One dispatch = one host phase of one decode step per
  socket: `B*H_kv = 128` instances (the model's 16 per channel × `C_sys = 8`),
  each with its own buffers, split statically over the threads (4 per thread).
  The master takes a timestamp (`CLOCK_MONOTONIC_RAW`), wakes the sleeping
  workers (futex), runs its own share, and stops the clock when every thread
  has finished: dispatch, work and barrier are inside the interval. The
  dispatch cost alone is measured by an empty kernel (`noop`, sleep and spin).
- **`C_lo` (R2).** Operands resident in cache: the same phase repeated on the same
  buffers. If the phase input exceeds 96 MiB (llama3.1-8b/70b at `d = 1`, the
  transposition), each thread cycles its instances through a private 3 MiB
  window (fits L2 + its L3 share), marked `alias_*` in the data; outputs are
  windowed the same way when they exceed 96 MiB. *Headline unit (2026-11-26):*
  the test is on input + output (> 96 MiB), and the output window has the
  input window's period (the outputs of the instances of one input window),
  so input + output stay <= ~3.4 MiB per thread. The first headline attempt
  under the old rule left llama3.1-8b's 96 MiB of FP32 Score outputs fresh
  beside 96 MiB of input windows (not cache-resident; INT8 Score 1.5x slower
  than at 768 instances); it was stopped after 18 launches and its raw data
  are kept in `data/headline/aborted-v0/` (not used).
- **`C_hi` (R2).** Operands cold: each repetition uses the next copy of the phase
  input from a rotating pool of ≥ 1 GiB (≥ 8× the 128 MiB L3; ≥ 2 copies) and
  the next output buffer from a ≥ 512 MiB pool, so inputs come from this
  machine's DRAM and outputs miss. 4 KiB pages (THP `madvise`, not requested).
- **Peak.** One (instance, query) block (≤ 256 KiB, L2-resident) per thread,
  repeated inside one ≥ 2 ms dispatch. Reported as a peak only.
- **Warm-up.** ≥ 0.6 s of all-thread FP32 adds at the start of every launch;
  10 untimed repetitions per config (3 for probes; flagged `warm=1`).
- **Repetitions and launches (R7).** 50 timed repetitions per phase config per
  launch (30 for 8 threads, 15 for 1 thread, 20 for the streaming runs, 200
  for `noop`), ≥ 30 accepted launches per unit. Units are run round-robin;
  inside a launch, configs are shuffled (seed = launch id) within groups that
  share an input arena.
- **Statistic (R7).** Median of per-launch medians; percentile bootstrap 95% CI
  over launches (10,000 resamples); p95/max/min of all timed samples. No
  sample is discarded.
- **Load gate (R3).** Non-benchmark CPU use in CPU-equivalents =
  (Δ busy jiffies in `/proc/stat` over all CPUs / `USER_HZ` − Δ CPU time of the
  benchmark process) / wall time. Threshold **0.75** (less than one busy core).
  A launch starts only after a 2 s pre-window ≤ 0.75 and is accepted only if
  the value during the launch is ≤ 0.75; `/proc/loadavg` is logged before and
  after every launch. The during-launch value subtracts two independently
  sampled CPU-time counters (jiffies vs. `getrusage`) and is noisy: values
  from −0.89 to +1.02 occur, the large negative ones in the 64-thread unit.
  It is therefore an approximate check; the pre-window value (no benchmark
  running) is exact to jiffy resolution.
- **Frequency (R4).** After its share of every dispatch (outside the timed
  interval) each thread runs 40,000 dependent 64-bit `add` instructions
  (latency 1 cycle on every x86 core) and times them: GHz = cycles / ns. Per
  repetition the min/median/max over threads is stored. Calibration: on one
  idle core the probe reads 4.41 GHz (machine max 4.42 GHz) and the FP32-add
  probe then gives exactly 32.0 lanes/cycle (2 FADD pipes × 16), i.e. the probe
  and the instruction peaks agree. No perf counters exist in the container.
- **FTZ/DAZ** set in every thread (MXCSR `0x9fc0`). No input is subnormal
  (exponent-0 FP8 codes decode to zero, as in the model).
- **Build (R4).** gcc 13.3.0, `-O3 -march=znver4 -mtune=znver4` with
  `-DVW=512 -mprefer-vector-width=512` or `-DVW=256 -mprefer-vector-width=256`
  (gcc 13 has no `znver5`). The kernels use explicit intrinsics through
  `simd.h`, so the width is set by `VW`, and `disasm_summary.txt` confirms zmm
  (512) and ymm (256) code in every kernel function.

## Kernel definitions

All kernels perform the model's host work on data in the model's formats
(decision H §2, §5, §10; workload W §7–§8). Transposition is ideal in the
model, so the PuD-side kernels start from horizontal one-byte values in the
native bitline order; the CPU transposition (N1) is a separate sensitivity
kernel.

- **`acc_score` / `acc_context`** (`score_accumulation`, `context_accumulation`):
  per (instance, query) the read-back partial sums in bitline order
  `[tile][chunk][j]` (`u` dot products per tile, `128/d` resp. `L/d` chunks)
  are decoded and summed in FP32 into one value per dot product. FP8: byte →
  BF16 (exact) → FP32, reassociated SIMD sum (not the ascending order of W §8;
  the ascending-order result differs only in rounding, see `check_*.txt`).
  INT8: int16 sums per ≤ 128 values, int32, one conversion — exact. Work =
  `outputs × (chunks − 1)` adds = the model's `score_adds` / `context_adds`.
- **`softmax`** (`softmax_elementwise`): per (instance, query) row of
  `L = 2048` FP32 scores: × `1/sqrt(128)`, max, `exp` (Cody–Waite + degree-6
  polynomial + `vscalefps`), sum, normalise, quantise to the run format exactly
  as `replay.encode_run_format` (FP8 nearest of {0, normals}, ties to smaller,
  saturating; INT8 per-row scale). Work = `n_inst*G*L` elements.
- **`phase_softmax`**: the model's whole `host_softmax` phase (accumulate one
  score row, softmax it) in one dispatch.
- **`base_score` / `base_context`** (processor-only `baseline_compute`): `Q·Kᵀ`
  (`G` queries share `K`) and `S·V` per instance on one-byte K/V in a blocked
  (VNNI/BF16-friendly) KV layout. INT8: `vpdpbusd` (Q+128 as u8 with in-kernel
  `−128·ΣK` compensation; S is non-negative u8). FP8: in-kernel decode of K/V
  to BF16 + `vdpbf16ps` (BF16 represents every FP8 E4M3/E5M2 value exactly;
  FP32 accumulation). Work = `n_inst*G*L*128` MACs per kernel. `naive_*`: scalar
  row-major loops (auto-vectorisation disabled) as the naive reference.
- **`transpose_v2h`** (N1): 8 bit-rows of 512 bitlines (`[group][plane][64 B]`)
  → 512 bytes, 8×8 byte transpose by unpack network + GFNI `vgf2p8affineqb`
  8×8 bit transpose; size = the Score partial-sum read-back at `(1,4)`.
- **Weight GEMVs (N5):** not measured; ISA-peak bound only (report).
- **`readbw`**: 32-thread AVX-512 read of 2 GiB (STREAM-style read-only
  reference for R6). **`peak_*`**: register-only instruction throughput.
- **Inputs (R5):** byte histograms from the repository's own functional-replay
  reference (PuD MUL/ADD tables of each run format, `replay.random_tensors`
  operands, d ∈ {1,4,8}) plus 1% uniformly drawn finite codes (covers the E4M3
  ±448 / E5M2 ±57,344 saturation range). The L0 E5M2 Context partial sums
  contain 0.7% inf/NaN codes, so most E5M2 Context folds are NaN — a property
  of the L0 PuD arithmetic, kept as is (NaN/inf additions have no timing
  penalty on this core; checked by equal E4M3/E5M2 times).
- **Outputs** go to memory and are sampled after every repetition into a
  checksum printed in each launch log (no dead-code elimination possible).

## Mapping to model parameters (`tools/pud_du_generator/host_model.py`)

| Measured quantity | Model parameter (today) | How it maps |
| --- | --- | --- |
| `acc_score` / `acc_context` rate (adds/ns per socket = model adds / phase time) per format and `(d,u)` | `host_accumulate_rate` = 1024 adds/ns/socket `[A]` | model time = `adds*C_sys/rate` per slice = socket adds / rate; one value per format needs a format-keyed parameter (new) |
| `softmax` rate (elements/ns per socket) | `host_elementwise_rate` = 0 (disabled) | value only |
| `phase_softmax` time | `host_softmax` phase = score acc + softmax | checks additivity (one dispatch instead of two) |
| `base_score` / `base_context` rate (MACs/ns per socket) | `baseline_compute = none` (0) | new measured mode with its own rate |
| `noop` (dispatch + barrier) | none | per-phase constant overhead, not in the model |
| `transpose_v2h` rate (B/ns per socket) | transposition ideal (`[U]`, 0 s) | sensitivity only |
| `C_lo` / `C_hi` | — | `C_lo` composed (`sum`: after the RD phase; `max`: overlapping it); `C_hi` diagnostic only, never composed (this machine's DRAM is close to the simulated bandwidth, report §7.5) |

## Headline-size unit (`head512_t32`, 2026-11-26)

`run.py` `set_headline`: the capacity-derived best point `(4,4)` at
`B*H_kv` = 3,072 instances per socket (gpt3-6.7b `B = 96` x 32 KV heads,
llama3.1-8b `B = 384` x 8), plus 128 and 768 instances; softmax and the
processor-only dot products also at 2,048 (`k = 1` best point `B = 64` /
256); `phase_softmax` at 128 / 3,072; `(4,4)` L2-block peaks; `noop`.
Formats E4M3, INT8 (all sizes) and E5M2 (128 / 3,072 accumulation, 3,072
others). `(1,16)` (the `k = 1` best point) cannot be measured: the FP8 fold
kernel supports `u <= 8`. Same protocol, gate (0.75) and statistic as the
main unit; above 128 instances `C_lo` uses the per-thread windows and `C_hi`
the streaming-run convention (cold rotating input pool, outputs in a 256 KiB
per-thread window).
