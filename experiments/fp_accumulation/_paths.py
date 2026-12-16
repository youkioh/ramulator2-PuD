"""Path setup shared by the FP-accumulation investigation scripts.

Importing this module puts the repository root, its ``python/`` and ``tools/``
directories, and this directory on ``sys.path``. Generated traces and results
go under ``OUT`` (``build/fp_accumulation`` by default, ignored by git); set
``FPACC_OUT`` to override it.
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for p in (HERE, REPO / "tools", REPO / "python", REPO):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

OUT = Path(os.environ.get("FPACC_OUT", REPO / "build" / "fp_accumulation"))
