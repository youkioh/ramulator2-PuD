#!/usr/bin/env bash
# Build the host-kernel benchmark in its 512-bit and 256-bit variants and
# record compiler, flags, source hash and a disassembly vector-width summary.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
CC=${CC:-gcc}
COMMON="-O3 -std=gnu11 -march=znver4 -mtune=znver4 -pthread -Wall -Wextra -Wno-unused-parameter"
FLAGS512="$COMMON -DVW=512 -mprefer-vector-width=512"
FLAGS256="$COMMON -DVW=256 -mprefer-vector-width=256"
$CC $FLAGS512 hk.c -o build/hk512 -lm
$CC $FLAGS256 hk.c -o build/hk256 -lm
{
  echo "date: $(date -Iseconds)"
  echo "compiler: $($CC --version | head -1)"
  echo "flags512: $FLAGS512"
  echo "flags256: $FLAGS256"
  echo "source sha256:"
  sha256sum hk.c kernels.h simd.h
} > build/build_info.txt
python3 disasm_summary.py build/hk512 build/hk256 > build/disasm_summary.txt
cat build/build_info.txt
cat build/disasm_summary.txt
