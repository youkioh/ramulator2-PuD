"""Offline DRAM energy of analytical host traffic (decision H §5).

``host_traffic_dram_analytical = bytes/64*(chips*E_RD + E_IO) +
bytes/8192*chips*E`` (streaming: one ACT+PRE per 8 KiB row), with every
constant taken from a PuDEnergy record. It belongs to layer totals, not to
attention-core totals, and is applied identically to the baselines.
"""
from tools.pud_energy.oracle import derive

BURST_BYTES = 64
ROW_BYTES = 8192


def host_traffic_dram_analytical(extra_dram_bytes, record):
    """DRAM energy (nJ per DIMM) of ``extra_dram_bytes`` streamed host bytes."""
    if extra_dram_bytes < 0:
        raise ValueError("extra_dram_bytes must be nonnegative")
    c, d = derive(record)
    chips = float(c["chips"])
    return (extra_dram_bytes / BURST_BYTES * (chips * d["E_RD"] + d["E_IO"]) +
            extra_dram_bytes / ROW_BYTES * chips * d["E"])
