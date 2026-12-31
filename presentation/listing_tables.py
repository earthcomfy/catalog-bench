"""Descriptive summaries for the separate ordered-page experiment."""

import json
from statistics import median

import listings

LABELS = {
    "plain": "Plain JSONB",
    "gin": "JSONB + GIN",
    "mixed": "GIN + ordered B-tree",
    "ordered": "JSONB + ordered B-tree",
    "flat": "Typed · brand",
    "cached": "Typed · brand + stored response",
    "typed": "Typed · ordered",
    "cover": "Typed · covering",
}
SLOTS = ("primary", "repeat", "variation")


def values(data, d, task, cohort="all"):
    """Return one list per trial. Preserve the observed order within each list."""
    popular = len(data["pages"])
    return [
        [
            ns
            for i, ns in zip(b["probes"], b["ns"], strict=True)
            if cohort == "all" or (cohort == "popular") == (i == popular)
        ]
        for b in data["blocks"]
        if b["design"] == d and b["task"] == task
    ]


def latency(data, d, task, cohort="all"):
    return median(v for trial in values(data, d, task, cohort) for v in trial) / 1000


def wal(data, d, task):
    blocks = [b for b in data["blocks"] if b["design"] == d and b["task"] == task]
    return (
        sum(b["counters"]["wal_bytes"] for b in blocks) / sum(len(b["ns"]) for b in blocks) / 1024
    )


def nodes(root):
    yield root
    for child in root.get("Plans", []):
        yield from nodes(child)


def path(plan):
    return next((n["Index Name"] for n in nodes(plan["Plan"]) if "Index Name" in n), "no index")


def resamples(data):
    probes = [json.loads(p[0])["brand"] for p in data["traces"]["selective"]] + [1, 4097]
    for cycle in data["resampling"]:
        for b in cycle["blocks"]:
            for j, brand in enumerate(probes):
                plan = b["plans"][j]
                scan = next(a for a in nodes(plan["Plan"]) if "Relation Name" in a)
                yield {
                    "arm": (b["design"], b["predicate"], b["mode"]),
                    "brand": brand,
                    "cohort": "rare"
                    if j < len(probes) - 2
                    else "popular"
                    if brand == 1
                    else "absent",
                    "iteration": cycle["iteration"],
                    "ns": b["ns"][j],
                    "index": path(plan),
                    "hits": cycle["histograms"][b["design"]]["interior"][j],
                    "estimate": scan["Plan Rows"],
                    "rejected": scan.get("Rows Removed by Filter", 0),
                }


def listing_tables(data, table, micros):
    result = []
    costs = []
    for d, name in LABELS.items():
        stats = data["storage"][d]
        page = values(data, d, "page", "rare")
        trials = [median(row) / 1000 for row in page]
        result.append(
            (
                name,
                micros(latency(data, d, "page", "rare")),
                f"{micros(min(trials))} – {micros(max(trials))}",
                micros(latency(data, d, "page", "popular")),
                *(
                    micros(latency(data, d, t))
                    for t in ("point", "insert", "update", "large_update")
                ),
            )
        )
        costs.append(
            (
                name,
                f"{stats['total'] / 2**20:.1f}",
                f"{sum(r[1] for r in stats['indexes']) / 2**20:.1f}",
                f"{sum(r[1] for r in stats['build']) / 1e9:.2f}",
                *(f"{wal(data, d, t):.1f}" for t in listings.w.WRITES),
            )
        )
    return table(
        "Client medians by request",
        [
            "Layout",
            "Rare page",
            "Rare trial range",
            "Brand 1 page",
            "Full JSON by ID",
            "Insert",
            "Increment",
            "Long increment",
        ],
        result,
    ) + table(
        "Allocated space, setup and cluster WAL per write",
        ["Layout", "Total MiB", "Index MiB¹", "Setup s", "Insert KiB", "Increment KiB", "Long KiB"],
        costs,
    )


def sampling_tables(data, table, micros):
    records = list(resamples(data))
    rows = []
    for arm in listings.ARMS:
        sample = [r for r in records if r["cohort"] == "rare" and r["arm"] == arm]
        counts = [
            sum(r["index"] == name for r in sample)
            for name in ("document_idx", "products_pkey", "ordered_idx", "no index")
        ]
        rows.append(
            (
                " · ".join(arm),
                len(sample),
                *counts,
                micros(median(r["ns"] for r in sample) / 1000),
                micros(max(r["ns"] for r in sample) / 1000),
            )
        )
    first = json.loads(data["traces"]["selective"][0][0])["brand"]
    samples = [r for r in records if r["brand"] == first and r["arm"] == listings.ARMS[0]]
    checks = []
    for row, analysis in zip(samples, data["resampling"], strict=True):
        count = analysis["count_plans"][0]["Plan"]["Plans"][0]
        checks.append(
            (
                str(row["iteration"]),
                row["hits"],
                count["Plan Rows"],
                count["Actual Rows"],
                row["index"],
                f"{row['rejected']:,}",
                micros(row["ns"] / 1000),
            )
        )
    return table(
        "Low-frequency pages across statistics samples",
        [
            "Table · predicate · plan",
            "Replays",
            "GIN",
            "Primary key",
            "Ordered",
            "No index",
            "Timed median",
            "Timed maximum",
        ],
        rows,
    ) + table(
        f"GIN containment · brand {first} · separate count and page replays",
        [
            "Sample",
            "Interior hits",
            "Count estimate",
            "Matches",
            "Page index",
            "Filtered out",
            "Timed call",
        ],
        checks,
    )
