"""Cost table for the opt-in corrected FP8 variants.

Run ``python3 -m tools.pud_operation_generator.fp8_corrected_report`` from the
repository root. Counts use the default-layout physical lowering (terminal
output exports removed), which is the convention of ``requirements.py``.
"""

from .fp8_corrected import CORRECTED_FP8_BUILDERS, LEVELS


# Continuous-time DDR4 PuD primitive latencies (ns) from
# docs/pud/decisions/pud-prada-commands-and-timing.md and
# docs/pud/references/ddr4-pud-timing-reference.md. RowCopy and NOT_COPY add
# one tCS = 4 ns per destination beyond the first.
PRADA_LATENCY_NS = {
    "RowCopy": 50.32,
    "TRA": 54.32,
    "5RA": 62.32,
    "NOT": 81.32,
    "NOT_COPY": 85.32,
}
PRIMITIVE_NAMES = {
    "RowCopy": "RowCopy",
    "NOT": "NOT",
    "NOT_COPY": "NOT_COPY",
    "TRA": "MAJ3",
    "5RA": "MAJ5",
}


def primitive_latency_ns(opcode, row_count):
    latency = PRADA_LATENCY_NS[opcode]
    if opcode in ("RowCopy", "NOT_COPY"):
        latency += 4.0 * (row_count - 2)
    return latency


def cost_record(builder):
    """Cost of the default-layout physical lowering (the convention quoted in the slides)."""
    from collections import Counter

    from .lowering import lower_to_physical, make_default_physical_layout

    lowered = lower_to_physical(builder, make_default_physical_layout(builder))
    counts = Counter(item.opcode for item in lowered.primitives)
    return {
        "symbolic_primitives": len(builder.trace),
        "primitives": len(lowered.primitives),
        "temporary_rows": lowered.additional_temporary_rows,
        "breakdown": {name: counts.get(op, 0) for op, name in PRIMITIVE_NAMES.items()},
        "latency_us": sum(
            primitive_latency_ns(item.opcode, len(item.physical_rows))
            for item in lowered.primitives
        )
        / 1000.0,
    }


def cost_table():
    """Rows for every format x op x level, including the existing l0 builders."""
    from . import fp8

    rows = []
    for format_name in ("e4m3", "e5m2"):
        for op in ("add", "mul"):
            baseline = getattr(fp8, f"build_{format_name}_{op}")()
            entries = [("l0", "existing", baseline)]
            entries += [
                (level, "existing", CORRECTED_FP8_BUILDERS[f"fp8-{format_name}-{op}-{level}"]())
                for level in LEVELS
            ]
            if op == "add":
                entries += [
                    (
                        level,
                        "optimized",
                        CORRECTED_FP8_BUILDERS[f"fp8-{format_name}-add-{level}-opt"](),
                    )
                    for level in ["l0", *LEVELS]
                ]
            base = cost_record(baseline)
            for level, datapath, builder in entries:
                record = cost_record(builder)
                growth = record["primitives"] - base["primitives"]
                record.update(
                    format=format_name,
                    op=op,
                    level=level,
                    datapath=datapath,
                    growth=growth,
                    growth_percent=100.0 * growth / base["primitives"],
                )
                rows.append(record)
    return rows


def main():
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Corrected FP8 variant cost table")
    parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = parser.parse_args()
    rows = cost_table()
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print(
        "| Format | Op | Level | Datapath | Temp rows | Primitives | vs L0 "
        "| RowCopy | NOT | NOT_COPY | MAJ3 | MAJ5 | Latency (us) |"
    )
    print("|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        counts = row["breakdown"]
        print(
            f"| {row['format'].upper()} | {row['op'].upper()} | {row['level']} "
            f"| {row['datapath']} | {row['temporary_rows']} | {row['primitives']:,} "
            f"| {row['growth']:+,} ({row['growth_percent']:+.1f}%) "
            f"| {counts['RowCopy']} | {counts['NOT']} | {counts['NOT_COPY']} "
            f"| {counts['MAJ3']} | {counts['MAJ5']} | {row['latency_us']:.3f} |"
        )


if __name__ == "__main__":
    main()
