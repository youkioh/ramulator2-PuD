"""`write_completion_delay` on every standard: WL + BL after the WRITE, or an explicit rejection.

Authority: docs/pud/decisions/pud-e2e-attention-host-model.md §4. The
write-latency/burst pair of each standard is its spec's own write-data end
(the WR->PRE expression less nWR).
"""

import pytest
import ramulator

from tests.controller_scheduling.harness import ControllerUnderTest
from tests.smoke.testcases import STANDARDS
from tests.utils import create_dram

WRITE_LATENCY = {
    "DDR3": ("nCWL", "nBL"),
    "DDR4": ("nCWL", "nBL"),
    "DDR4_PuD": ("nCWL", "nBL"),
    "DDR4_PuD_Movement": ("nCWL", "nBL"),
    "DDR5": ("nCWL", "nBL"),
    "GDDR6": ("nCWL", "nBL"),
    "GDDR7": ("nWL", "nBL"),
    "HBM1": ("nCWL", "nBL"),
    "HBM2": ("nCWL", "nBL"),
    "HBM3": ("nCWL", "nBL"),
    "HBM4": ("nCWL", "nBL"),
    "LPDDR5": ("nCWL", "nBL_min"),
}
REJECTED = {"LPDDR6"}  # Write recovery from nWL + nBL_max, reads/WCK use nBL_min.


def controller(name, **params):
    cfg = STANDARDS[name]
    ctrl_cls = getattr(ramulator.controller, cfg["controller_class"])
    return ControllerUnderTest(ctrl_cls(
        dram=create_dram(cfg), scheduler=ramulator.scheduler.FRFCFS(), row_policy=ramulator.row_policy.Open(),
        addr_mapper=ramulator.addr_mapper.PassThroughAddrMapper(),
        refresh_manager=ramulator.refresh_manager.NoRefresh(), **params))


def write_completion(name, **params):
    h = controller(name, **params)
    h.send_tracked_write([0] * len(h.level_names))
    history = h.run_until_idle(2000)
    (issued,) = [c for c in history if c.command in ("WR", "WR_S")]
    (done,) = h.completions()
    return h, [c.command for c in history], done["depart"] - issued.clk


def test_every_smoke_standard_is_classified():
    assert set(STANDARDS) == set(WRITE_LATENCY) | REJECTED


@pytest.mark.parametrize("name", sorted(WRITE_LATENCY))
def test_delayed_write_completes_wl_plus_bl_after_its_write(name):
    h, plain_commands, plain = write_completion(name)
    assert plain == 0  # Default: the callback runs at retirement.
    _, commands, delayed = write_completion(name, write_completion_delay=True)
    assert commands == plain_commands
    assert delayed == sum(h.timing(t) for t in WRITE_LATENCY[name])


@pytest.mark.parametrize("name", sorted(REJECTED))
def test_standards_without_one_write_burst_reject_the_flag(name):
    write_completion(name)  # Default unchanged.
    with pytest.raises(RuntimeError, match=f"write_completion_delay is not supported for DRAM standard '{name}'"):
        controller(name, write_completion_delay=True)
