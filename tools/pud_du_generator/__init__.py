"""Full-row PRADA d/u Score/Context layouts for decode attention.

Authority: docs/pud/decisions/pud-fullrow-salp-du-workload.md (W) and
docs/pud/decisions/pud-e2e-attention-host-model.md (H). This package owns
placement (``layout``), full-row operation streams (``operations``), the
phase plan (``workload``), functional replay against a NumPy reference
(``replay``), the PUD_TRACE 3 writer and manifest (``trace``), and the
simulator runner (``simulate``; CLI ``python -m tools.pud_du_generator``).
"""
from .shapes import SHAPES, layer_flops, n_inst_for
from .layout import DuLayout, LayoutError, TransferGroup, TransferRecord, variant_label
from .operations import PuDProgram, build_program
from .workload import DuWorkload, Phase

__all__ = [
    "SHAPES", "layer_flops", "n_inst_for",
    "DuLayout", "LayoutError", "TransferGroup", "TransferRecord", "variant_label",
    "PuDProgram", "build_program", "DuWorkload", "Phase",
]
