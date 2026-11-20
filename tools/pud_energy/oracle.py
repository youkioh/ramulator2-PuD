"""Offline oracle for the PuDEnergy plugin record (decision E §9).

Recomputes every dynamic energy category, and the background categories, from
the record's ``constants``, timing values, ``command_counts`` and residency,
independently of the plugin's derived values. The arithmetic mirrors the
plugin's (decision E §2-§5), so equality holds to floating-point tolerance.
PuD-phase counts are keyed by the request's ``k`` and scaled per E §4
(primary ``0.496 + 0.504k``, upper ``k``); conventional roles are never
``k``-scaled (their counts sum over every key).
"""
import argparse
import json
import math
from pathlib import Path

DYNAMIC = ("conventional_act", "conventional_pre", "rd", "wr", "io", "ref",
           "pud_wordline", "pud_sense", "pud_n", "pud_pre")
BACKGROUND = ("background_active", "background_precharged", "background_salp_extra")

# PuD command roles and their per-chip energy expressed through derived terms.
_PUD_TERMS = (("ACT_PUD", "pud_wordline"), ("ACT_PUD_OC", "pud_wordline"),
              ("ACT_PUD_S", "pud_sense"), ("ACT_PUD_S_OC", "pud_sense"),
              ("N", "pud_n"), ("PREpb_PUD", "pud_pre"))


def load(path):
    return json.loads(Path(path).read_text())


def derive(record):
    """Per-chip derived constants from raw constants and timing (decision E §2)."""
    c = {name: entry["value"] for name, entry in record["constants"].items()}
    t = {name: record["derived"][name]["value"] for name in
         ("nRAS", "nRP", "nRC", "nBL", "nREFI", "nRFC", "nFAW")}
    tck_ns = record["tck_ps"] / 1000.0
    tras, trp, trc = t["nRAS"] * tck_ns, t["nRP"] * tck_ns, t["nRC"] * tck_ns
    vpp_act = c["vpp"] * (c["ipp0"] * trc - c["ipp3n"] * (tras + trp)) / 1000.0
    d = dict(tck_ns=tck_ns, **t)
    d["E_ACT_VPP_unclamped"] = vpp_act
    d["E_ACT"] = c["vdd"] * (c["idd0"] - c["idd3n"]) * tras / 1000.0 + max(0.0, vpp_act)
    d["E_PRE"] = c["vdd"] * (c["idd0"] - c["idd2n"]) * trp / 1000.0
    d["E"] = d["E_ACT"] + d["E_PRE"]
    d["E_RD"] = c["vdd"] * (c["idd4r"] - c["idd3n"]) * t["nBL"] * tck_ns / 1000.0
    d["E_WR"] = c["vdd"] * (c["idd4w"] - c["idd3n"]) * t["nBL"] * tck_ns / 1000.0
    d["E_REF"] = c["vdd"] * (c["idd5r"] - c["idd2n"]) * t["nREFI"] * tck_ns / 1000.0
    d["P_PRE_STBY"] = c["vdd"] * c["idd2n"]
    d["P_ACT_STBY"] = c["vdd"] * c["idd3n"] + c["vpp"] * c["ipp3n"]
    d["P_SALP_EXTRA"] = (c["idd3n"] - c["idd2n"]) * c["vdd"] / record["banks_per_rank"]
    d["E_IO"] = c["io_energy_pj_per_bit"] * 512.0 / 1000.0
    return c, d


def _total(counts, role):
    return float(sum(counts.get(role, {}).values()))


def recompute(record):
    """Return ``(energy_nj, energy_upper_nj)`` recomputed from the record."""
    c, d = derive(record)
    counts = record["command_counts"]
    chips = float(c["chips"])
    p = dict.fromkeys(DYNAMIC + BACKGROUND, 0.0)
    p["conventional_act"] = chips * d["E_ACT"] * _total(counts, "ACT")
    p["conventional_pre"] = chips * d["E_PRE"] * (
        _total(counts, "PREpb") + float(record["pre_all_closed_banks"]) +
        _total(counts, "RDA") + _total(counts, "WRA"))
    p["rd"] = chips * d["E_RD"] * (_total(counts, "RD") + _total(counts, "RDA"))
    p["wr"] = chips * d["E_WR"] * (_total(counts, "WR") + _total(counts, "WRA"))
    p["io"] = d["E_IO"] * (_total(counts, "RD") + _total(counts, "RDA") +
                           _total(counts, "WR") + _total(counts, "WRA"))
    p["ref"] = chips * d["E_REF"] * _total(counts, "REFab")
    u = dict(p)
    e, wl, oc = d["E"], c["wordline_increment"], c["oc_energy_fraction"]
    per_chip = {"ACT_PUD": wl * e, "ACT_PUD_OC": wl * e + oc * e, "ACT_PUD_S": d["E_ACT"],
                "ACT_PUD_S_OC": d["E_ACT"] + oc * e, "N": c["n_energy_fraction"] * e,
                "PREpb_PUD": d["E_PRE"]}
    periphery = c["salp_periphery_fraction"]
    for role, category in _PUD_TERMS:
        dimm = chips * per_chip[role]
        for k_text, n in sorted(counts.get(role, {}).items(), key=lambda kv: int(kv[0])):
            k = float(int(k_text))
            p[category] += dimm * (periphery + (1.0 - periphery) * k) * n
            u[category] += dimm * k * n
    residency = record["residency_cycles"]
    for name, power, cycles in (
            ("background_active", d["P_ACT_STBY"], residency["active_standby"]),
            ("background_precharged", d["P_PRE_STBY"], residency["precharged_standby"]),
            ("background_salp_extra", d["P_SALP_EXTRA"], residency["salp_extra_subarray_cycles"])):
        p[name] = u[name] = chips * power * d["tck_ns"] / 1000.0 * float(cycles)
    return p, u


def check(record, rel=1e-12, abs_tol=1e-9):
    """List of ``(map, category, plugin, oracle)`` mismatches; empty when equal."""
    p, u = recompute(record)
    bad = []
    for key, ours in (("energy_nj", p), ("energy_upper_nj", u)):
        for category, value in ours.items():
            got = record[key][category]
            if not math.isclose(got, value, rel_tol=rel, abs_tol=abs_tol):
                bad.append((key, category, got, value))
    return bad


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path, help="PuDEnergy JSON record (<path>.ch<N>)")
    args = parser.parse_args(argv)
    bad = check(load(args.record))
    for key, category, got, value in bad:
        print(f"MISMATCH {key}.{category}: plugin {got!r} oracle {value!r}")
    print("oracle: OK" if not bad else f"oracle: {len(bad)} mismatch(es)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
