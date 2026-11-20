"""Prior-art, count-based PuD energy (CACTI-constant style; decision E §9).

PuD requests only; no background, refresh, I/O, or movement energy. CACTI 7
DDR4 8 KB-row constants via pLUTo, per DIMM row:

    ACT 0.207 nJ, PRE 0.458 nJ
    RowCopy(n dst) (1+n)*ACT + PRE     MAJ3 (ACT+PRE)*1.44   MAJ5 (ACT+PRE)*1.88
    NOT 2*ACT + PRE                    NOT_COPY 3*ACT + PRE

``k``-subarray requests scale linearly (``*k``). The result is reported beside
the plugin's ``dynamic_comparable`` total; it is a comparison, not a model.

Request counts are keyed by ``(type, k, destinations)``; ``destinations`` is
only meaningful for RowCopy (use ``None`` otherwise). Helpers build them from
a PuD trace, from controller statistics, or from a plain mapping.
"""
import argparse
import json
from collections import Counter
from pathlib import Path

CACTI_ACT_NJ = 0.207
CACTI_PRE_NJ = 0.458
COMPUTE_TYPES = ("RowCopy", "MAJ3", "MAJ5", "NOT", "NOT_COPY")
MOVEMENT_TYPES = ("LC-MOV", "GB-MOV")


def request_energy_nj(type_name, destinations=1, k=1, act=CACTI_ACT_NJ, pre=CACTI_PRE_NJ):
    """Prior-art energy of one PuD request in nJ per DIMM."""
    if type_name == "RowCopy":
        if destinations is None or destinations < 1:
            raise ValueError("RowCopy needs at least one destination")
        base = (1 + destinations) * act + pre
    elif type_name == "MAJ3":
        base = (act + pre) * 1.44
    elif type_name == "MAJ5":
        base = (act + pre) * 1.88
    elif type_name == "NOT":
        base = 2 * act + pre
    elif type_name == "NOT_COPY":
        base = 3 * act + pre
    else:
        raise ValueError(f"no prior-art energy for request type {type_name!r}")
    return base * k


def normalize(requests):
    """Accept ``{(type, k, dst): n}``, ``{type: n}`` or ``{type: {dst: n}}``."""
    out = Counter()
    for key, value in requests.items():
        if isinstance(key, tuple):
            type_name, k, dst = key
            out[(type_name, int(k), dst)] += int(value)
        elif isinstance(value, dict):
            for dst, n in value.items():
                out[(key, 1, int(dst) if key == "RowCopy" else None)] += int(n)
        else:
            if key == "RowCopy":
                raise ValueError("RowCopy counts need destinations: use {'RowCopy': {n_dst: count}}")
            out[(key, 1, None)] += int(value)
    return out


def prior_art_totals(requests, act=CACTI_ACT_NJ, pre=CACTI_PRE_NJ):
    """Per-type and total prior-art energy; movement requests are counted only."""
    by_type = Counter()
    counted = Counter()
    unmodelled = Counter()
    for (type_name, k, dst), n in sorted(normalize(requests).items(), key=str):
        if type_name in MOVEMENT_TYPES:
            unmodelled[type_name] += n
            continue
        by_type[type_name] += n * request_energy_nj(type_name, dst, k, act, pre)
        counted[type_name] += n
    return dict(schema="pud-energy-prior-art", schema_version=1,
                constants=dict(act_nj=act, pre_nj=pre, source="CACTI 7 DDR4 8 KB row via pLUTo",
                               k_scaling="linear"),
                requests=dict(counted), unmodelled_requests=dict(unmodelled),
                energy_nj_by_type=dict(by_type), total_nj=sum(by_type.values()))


def requests_from_pud_trace(path):
    """Count physical PuD requests of a PUD_TRACE file (versions 1, 2, 3).

    Version 1/2 requests have ``k = 1``; a version-3 compute line carries ``k``
    after its mat endpoints. WR/RD records are conventional and not counted.
    """
    counts = Counter()
    lines = Path(path).read_text().splitlines()
    version = {"PUD_TRACE": 1, "PUD_TRACE 2": 2, "PUD_TRACE 3": 3}.get(lines[0].strip() if lines else "")
    if version is None:
        raise ValueError("not a PUD_TRACE file")
    depth = 4 if version == 1 else None  # legacy traces use the DDR4 hierarchy
    for line in lines[1:]:
        fields = line.split()
        if not fields:
            continue
        op = fields[0]
        if op == "BANK_LEVELS":
            depth = len(fields) - 1
        if op not in COMPUTE_TYPES + MOVEMENT_TYPES:
            continue
        if depth is None:
            raise ValueError("PUD_TRACE request before BANK_LEVELS")
        values = fields[1:]
        k = int(values[depth + 2]) if version == 3 else 1
        rows = values[depth + (3 if version == 3 else 2):]
        dst = len(rows) - 1 if op == "RowCopy" else None
        counts[(op, k, dst)] += 1
    return counts


def requests_from_controller_stats(stats, rowcopy_destinations=None):
    """Counts from controller ``num_pud_<type>_reqs_completed`` statistics.

    Controller statistics do not record RowCopy destination counts; pass a
    ``{n_dst: fraction or count}`` mapping when RowCopy requests are present.
    """
    names = {"RowCopy": "rowcopy", "MAJ3": "maj3", "MAJ5": "maj5", "NOT": "not",
             "NOT_COPY": "not_copy", "LC-MOV": "lcmov", "GB-MOV": "gbmov"}
    counts = Counter()
    for type_name, stat in names.items():
        n = int(stats.get(f"num_pud_{stat}_reqs_completed", 0))
        if not n:
            continue
        if type_name == "RowCopy":
            if not rowcopy_destinations:
                raise ValueError("RowCopy requests present: rowcopy_destinations is required")
            given = sum(rowcopy_destinations.values())
            if given != n:
                raise ValueError("rowcopy_destinations must sum to the RowCopy count")
            for dst, m in rowcopy_destinations.items():
                counts[(type_name, 1, int(dst))] += int(m)
        else:
            counts[(type_name, 1, None)] += n
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("trace", type=Path, help="PUD_TRACE file")
    parser.add_argument("--record", type=Path, help="PuDEnergy record to print dynamic_comparable beside")
    args = parser.parse_args(argv)
    result = prior_art_totals(requests_from_pud_trace(args.trace))
    if args.record:
        record = json.loads(args.record.read_text())
        result["plugin_dynamic_comparable_nj"] = record["totals_nj"]["dynamic_comparable"]
        result["plugin_dynamic_comparable_upper_nj"] = record["totals_nj"]["dynamic_comparable_upper"]
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
