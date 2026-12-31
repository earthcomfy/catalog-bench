"""Generate an offline HTML report and shareable figure from completed runs."""

import argparse
import csv
import gzip
import json
import os
from collections import defaultdict
from html import escape
from pathlib import Path
from statistics import median
from urllib.parse import quote

import review_updates
import verify
import verify_listings
from presentation import DESIGNS, ICONS, WORKLOADS
from presentation import listing_tables as lt
from presentation.figures import (
    fonts,
    matrix_chart,
    micros,
    notices,
    population,
    ranks,
    relative,
    reversal_count,
    reversed_order,
    selected_chart,
    share_chart,
    version,
)
from presentation.figures import median_us as mid


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load(path):
    path = Path(path)
    stats = verify.validated(path)

    def read(name):
        return json.loads((path / name).read_text(encoding="utf-8"))

    manifest = read("manifest.json")
    sql = read("sql.json")
    checks = read("checks.json")
    groups = defaultdict(lambda: defaultdict(list))
    probes = defaultdict(list)
    for row in read_csv(path / "samples.csv"):
        probes[row["design"], row["workload"], int(row["probe"])].append(int(row["ns"]))
        groups[row["design"], row["workload"]][int(row["trial"])].append(int(row["ns"]))
    if set(groups) != {(d, w) for d in DESIGNS for w in WORKLOADS}:
        raise ValueError("Incomplete or unexpected workload matrix")
    trial_values = {
        key: [median(trials[t]) / 1000 for t in sorted(trials)] for key, trials in groups.items()
    }
    storage = {d: [0, 0, 0] for d in DESIGNS}
    for r in read_csv(path / "storage.csv"):
        for i, key in enumerate(("heap", "toast", "indexes")):
            storage[r["design"]][i] += int(r[key])
    if any(not sum(row) for row in storage.values()):
        raise ValueError("Missing storage data")
    plans = {(d, w): read(f"plans/{d}-{w}.json")[0]["Plan"] for d in DESIGNS for w in WORKLOADS}
    return {
        "path": path,
        "meta": manifest,
        "stats": stats,
        "sql": sql,
        "checks": checks,
        "storage": storage,
        "plans": plans,
        "trial_values": trial_values,
        "controls": read("controls.json"),
        "trace": read("traces.json"),
        "probe_us": {k: median(times) / 1000 for k, times in probes.items()},
        "order": read("order.json"),
        "costs": read_csv(path / "write-cost.csv"),
        "build": read_csv(path / "build.csv"),
        "study": read("controls-study.json"),
        "extras": read("extras.json"),
        "startup": read("startup.json"),
        "service": read("service.json"),
        "paced": read("paced.json"),
    }


def plan_lines(plan, depth=0):
    label = plan["Node Type"]
    if "Index Name" in plan:
        label += " via " + plan["Index Name"]
    if "Relation Name" in plan:
        label += " on " + plan["Relation Name"]
    yield "  " * depth + label
    for child in plan.get("Plans", []):
        yield from plan_lines(child, depth + 1)


def storage_table(run):
    amounts = run["storage"]
    limit = max(sum(row) for row in amounts.values())
    chunks = [
        '<div class="store head"><span>Design</span><span>Size in MiB</span>'
        "<span>Heap</span><span>TOAST</span><span>Indexes</span><span>Total</span></div>"
    ]
    for d, (name, _) in DESIGNS.items():
        row = amounts[d]
        bars = "".join(f'<i style="--share:{v * 100 / limit:.5f}%"></i>' for v in row)
        vals = "".join(
            f'<span><small class="sr-only">{label} MiB </small>{v / 2**20:,.1f}</span>'
            for label, v in zip(("Heap", "TOAST", "Indexes"), row, strict=True)
        )
        chunks.append(
            f'<div class="store"><span>{name}</span><span class="bar">{bars}</span>'
            f'{vals}<b><small class="sr-only">Total MiB </small>{sum(row) / 2**20:,.1f}</b></div>'
        )
    return "".join(chunks)


def evidence(base):
    links = {
        "samples.csv": "Raw samples",
        "summary.csv": "Summary",
        "traces.json": "Parameter traces",
        "order.json": "Warmups and order",
        "sql.json": "SQL",
        "storage.csv": "Storage",
        "checks.json": "Correctness",
        "manifest.json": "Run manifest",
        "indexes.csv": "Index definitions",
        "controls.json": "Alternate operators",
        "plan-index.json": "Plan index",
        "write-cost.csv": "WAL and row counters",
        "build.csv": "Build times",
        "startup.json": "First calls",
        "controls-study.json": "Query experiments",
        "extras.json": "Write experiments",
        "service.json": "Closed-loop results",
        "service.csv.gz": "Closed-loop samples",
        "paced.json": "Paced results",
        "paced.csv.gz": "Paced samples",
        "preflight.json": "Run configuration",
        "setup.sql": "Setup SQL",
        "settings.json": "PostgreSQL settings",
        "relations.csv": "Table sizes",
    }
    return "".join(f'<a href="{base}{file}">{label}</a>' for file, label in links.items())


def targets(run, task):
    return len({p[0] for p in run["trace"][task]})


def large_scope(run):
    return (
        f"Updates to large products reuse {targets(run, 'large_update'):,} distinct targets across "
        f"{run['meta']['trials']} trials per design, drawn from "
        f"{run['meta']['distribution']['large_count']:,} eligible products with long descriptions."
    )


def icon(key):
    return f'<svg aria-hidden="true" viewBox="0 0 24 24"><path d="{ICONS[key]}"/></svg>'


def rate(ratio):
    if 0.9995 <= ratio < 1:
        return "&gt;99.9%"
    if ratio < 0.00001:
        return "&lt;0.001%"
    return f"{ratio * 100:.3f}%" if ratio < 0.01 else f"{ratio * 100:.1f}%"


def workload_scope(run, w):
    stats = run["stats"]["rel", w]
    unit = (
        "lookups"
        if w == "point"
        else "queries"
        if w in ("selective", "broad", "nested", "range")
        else "writes"
    )
    if w == "point":
        context = f"{targets(run, w)} warmed IDs"
    elif unit == "queries":
        counts = run["checks"]["reads"]["rel"][w]
        context = f"{min(counts):,}–{max(counts):,} matches"
    elif w == "insert":
        context = "Staged documents"
    else:
        context = f"{targets(run, w)} distinct IDs"
    return f"{stats['n']:,} {unit} per design   ·   {stats['trials']} trials   ·   {context}"


def ranking(runs, w, index):
    compare = len(runs) == 2
    run = runs[0]
    mode = "compare" if compare else str(index)
    view = "Compare" if compare else f"Run {index + 1}"
    title = WORKLOADS[w][0]
    heads = (
        "<span>Run 1</span><span>Run 2</span><span>Change</span>"
        if compare
        else f"<span>Median {icon('dn')}</span><span>P95</span>"
    )
    scale = "Relative speed by run" if compare else "Relative speed"
    rows = [
        f'<section class="board" data-work="{w}" data-mode="{mode}" aria-label="{title} · {view}" {"hidden" if w != "point" or mode != "0" else ""}>',
        f'<div class="grid heading"><span>Schema design</span><span>{scale} {icon("up")}</span>{heads}</div>',
    ]
    order = ranks(run, w)
    rank = 0
    for i, d in enumerate(order):
        if not i or mid(run, d, w) != mid(run, order[i - 1], w):
            rank = i + 1
        name, desc = DESIGNS[d]
        if d == "rel" and w != "point":
            desc = "Columns + four subtype tables"
        bars = []
        times = []
        for j, r in enumerate(runs):
            ratio = relative(r, d, w)
            win = " win" if ratio == 1 else ""
            prefix = f"Run {j + 1}" if compare else "Median"
            bars.append(
                f'<div class="speed{win}" data-label="{prefix}"><span class="track"><i style="--width:{ratio * 100:.8f}%"></i></span><span><small class="sr-only">{prefix} relative speed </small>{rate(ratio)}</span></div>'
            )
            times.append(
                f'<span class="time{win}"><small>{prefix}</small>{micros(mid(r, d, w))}</span>'
            )
        if compare:
            change = 100 * (mid(runs[1], d, w) / mid(run, d, w) - 1)
            times.append(f'<span class="tail"><small>Change</small>{change:+.1f}%</span>')
        else:
            times.append(
                f'<span class="tail"><small>P95</small>{micros(run["stats"][d, w]["p95_us"])}</span>'
            )
        rows.append(
            f'<div class="grid item" data-design="{d}"><div class="design"><span>{rank:02}</span>{icon(d)}'
            f"<div><b>{name}</b><small>{desc}</small></div></div>"
            f'<div class="bars">{"".join(bars)}</div>{"".join(times)}</div>'
        )
    note = (
        "Ranked by Run 1. Each run has its own baseline. Positive changes mean higher latency."
        if compare
        else "Longer bars are faster. Relative speed = fastest median ÷ each median."
    )
    if not compare and not run["stats"]["rel", w]["p95_us"]:
        note += " P95 requires 100 samples."
    rows.append(
        f'<div class="footnote"><span>{note}</span><span>{workload_scope(run, w)}</span></div>'
    )
    rows.append(f"<template>{escape(selected_chart(runs, w, index))}</template></section>")
    return "".join(rows)


def supporting(run, w, base):
    queries = [
        f"<p>{WORKLOADS[w][1]}</p><p>Plan trees show the first probe. PostgreSQL ran EXPLAIN ANALYZE separately and rolled back any writes.</p>"
    ]
    trials = []
    fastest = [
        min(run["trial_values"][d, w][i] for d in DESIGNS) for i in range(run["meta"]["trials"])
    ]
    for d in ranks(run, w):
        name = DESIGNS[d][0]
        lines = "\n".join(plan_lines(run["plans"][d, w]))
        queries.append(
            f'<h4>{name} · <a href="{base}plans/{d}-{w}.json">Full plan</a></h4>'
            f"<pre>{escape(run['sql'][d][w].strip())}</pre><pre>{escape(lines)}</pre>"
        )
        if w in ("selective", "broad", "nested", "range"):
            links = " ".join(
                f'<a href="{base}plans/{d}-{w}-p{n}.json">Probe {n}</a>'
                for n in range(2, len(run["trace"][w]) + 1)
            )
            queries.append(f'<div class="links">{links}</div>')
        if w in run["controls"].get(d, {}):
            queries.append(
                f'<p><a href="{base}plans/{d}-{w}-control.json">Alternate operator plan</a></p>'
                f"<pre>{escape(run['controls'][d][w].strip())}</pre>"
            )
        values = run["trial_values"][d, w]
        stats = run["stats"][d, w]
        series = " · ".join(map(micros, values))
        leads = sum(v == best for v, best in zip(values, fastest, strict=True))
        trials.append(
            f'<div class="series"><b>{name}</b><span>{series}</span>'
            f"<small>Fastest in {leads} of {len(values)} trials · Range {micros(min(values))} to {micros(max(values))}"
            f" · Mean per call {micros(stats['mean_us'])} · Total {stats['total_us'] / 1000:,.2f} ms</small></div>"
        )
    if w in ("selective", "broad", "nested", "range"):
        counts = run["checks"]["reads"]["rel"][w]
        queries.append(
            table(
                "Median latency by probe",
                ["Design", *(f"{i} · {count:,} matches" for i, count in enumerate(counts, 1))],
                [
                    (name, *(micros(run["probe_us"][d, w, i]) for i in range(1, len(counts) + 1)))
                    for d, (name, _) in DESIGNS.items()
                ],
            )
        )
        queries.append("<h4>Parameters and order</h4>")
        for i, params in enumerate(run["trace"][w], 1):
            values = escape(", ".join(map(str, params)))
            queries.append(f"<p>Query {i} · {values} · {counts[i - 1]:,} matches</p>")
        for block in run["order"]["blocks"]:
            if block["design"] == "rel" and block["workload"] == w:
                order = " → ".join(map(str, block["timed"]))
                queries.append(f"<p>Trial {block['trial']} · {order}</p>")
    return "".join(queries), "".join(trials)


def leaders(data, w):
    fastest = min(mid(data, d, w) for d in DESIGNS)
    return {d for d in DESIGNS if mid(data, d, w) == fastest}


def replication(runs):
    if len(runs) < 2:
        return ""
    changes = [
        abs(100 * (mid(runs[1], d, w) / mid(runs[0], d, w) - 1)) for d in DESIGNS for w in WORKLOADS
    ]
    note = (
        f"Across {len(changes)} design and workload pairs, the median absolute change in median latency "
        f"from Run 1 to Run 2 was {median(changes):.2f}%. The largest was {max(changes):.2f}%."
    )
    same = sum(leaders(runs[0], w) == leaders(runs[1], w) for w in WORKLOADS)
    note += f" The same design or tied group led in {same} of {len(WORKLOADS)} workloads."
    if all(reversed_order(r) for r in runs):
        count, n = reversal_count(runs)
        note += f" Full product lookups and brand counts ranked the designs in reverse order by pooled median in both runs. The reversal held in {count} of {n} trial pairs matched by trial number."
    rows = []
    for task, a, b, label in [
        ("point", "rel", "plain", "Full lookup · subtypes / plain JSONB"),
        ("point", "flat", "plain", "Full lookup · one row / plain JSONB"),
        ("selective", "plain", "gin", "Brand count · plain JSONB / GIN"),
        ("selective", "expr", "generated", "Brand count · expression / generated"),
        ("update", "hybrid", "hot", "Review · JSONB / typed"),
        ("large_update", "hybrid", "hot", "Long product · JSONB / typed"),
    ]:
        ratios = []
        wins = []
        clear = []
        for run in runs:
            x, y = mid(run, a, task), mid(run, b, task)
            ratios.append(x / y)
            clear.append(abs(x - y) > max(1, 0.05 * min(x, y)))
            n = len(run["trace"][task])
            count = sum(
                run["probe_us"][a, task, i] > run["probe_us"][b, task, i] for i in range(1, n + 1)
            )
            wins.append(f"{count}/{n}")
        passed = all(clear) and (ratios[0] - 1) * (ratios[1] - 1) > 0
        rows.append((label, *(f"{v:,.2f}×" for v in ratios), *wins, "Yes" if passed else "No"))
    return (
        f"<h3>Across runs</h3><p>{note} Load and cache state can affect timings.</p>"
        + table(
            "Main contrasts and consistency by input",
            ["First / second", "Run 1", "Run 2", "Inputs · 1", "Inputs · 2", "Clears threshold"],
            rows,
        )
        + "<p>Ratios above one favor the second design. Input counts show how often it had a lower median on the same ID or brand across trials. Threshold requires the same pooled direction and a gap above both 5% of the faster median and 1 µs in both runs. Repeated inputs are correlated.</p>"
    )


def table(title, columns, rows):
    heads = "".join(f'<th scope="col">{escape(h)}</th>' for h in columns)
    body = []
    for label, *values in rows:
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in values)
        body.append(f'<tr><th scope="row">{escape(label)}</th>{cells}</tr>')
    return (
        f'<div class="scroll" tabindex="0" role="group" aria-label="{escape(title)}">'
        f"<table><caption>{escape(title)}</caption><thead><tr>{heads}</tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def seed_study_panel(runs, variation):
    if not variation:
        return ""
    base = _base(variation["path"], runs[0]["path"])
    m = variation["meta"]

    def names(data, w):
        best = leaders(data, w)
        return " / ".join(name for d, (name, _) in DESIGNS.items() if d in best)

    rows = [
        (title, *(names(r, w) for r in [*runs, variation])) for w, (title, _) in WORKLOADS.items()
    ]
    return (
        '<details id="variation"><summary>'
        + icon("book")
        + "Seed sensitivity <small>Separate population and trace</small>"
        + icon("down")
        + "</summary>"
        f"<p>The additional run used catalog seed {m['seed']} and trace seed {m['trace_seed']}. "
        "It stays separate from the matched pair. Changes can reflect the data, the probes, the order or system load.</p>"
        + table(
            "Fastest pooled median within each run",
            ["Workload", "Run 1", "Run 2", "Seed variation"],
            rows,
        )
        + f'<div class="links"><a href="{base}report.html">Open seed variation</a>'
        f'<a href="{base}matrix.svg">All workloads</a><a href="{base}summary.csv">Summary</a>'
        f'<a href="{base}samples.csv">Samples</a><a href="{base}manifest.json">Manifest</a></div></details>'
    )


def write_cost(run):
    rows = []
    for d, (name, _) in DESIGNS.items():
        build = sum(int(r["ns"]) for r in run["build"] if r["design"] == d)
        vals = [name, f"{build / 1e9:,.3f} s"]
        for task in ("insert", "update", "large_update"):
            blocks = [r for r in run["costs"] if r["design"] == d and r["workload"] == task]
            n = run["stats"][d, task]["n"]
            wal = sum(int(row["wal_bytes"]) for row in blocks)
            vals.append(f"{wal / n / 1024:,.2f}")
            if task != "insert":
                hot = sum(int(row["hot_updated"]) for row in blocks)
                vals.append(f"{hot / n:.1%}")
        rows.append(vals)
    return table(
        "Setup time and write-ahead log per operation (KiB)",
        ["Design", "Setup", "Insert", "Update", "HOT", "Large update", "HOT"],
        rows,
    )


def write_experiments(run):
    data = run["extras"]
    calls = len(data["stock"]["rel"]["ns"])
    panels = [
        f"<h4>Separate write experiments</h4><p>Each condition uses one pass of {calls} writes. "
        f"The stock test uses the full catalog. Fillfactor and brand tests use a subset of {data['subset_rows']:,} products. "
        "The description test inserts into empty tables. Treat these small samples as diagnostics.</p>"
    ]
    for study, title in (
        ("stock", "Increment stock"),
        ("length", "Insert by description length"),
        ("fillfactor", "Update reviews by table fillfactor"),
        ("brand", "Primary key plus one brand index"),
    ):
        heads = ["Design", "Median", "WAL KiB/call"]
        if study != "length":
            heads.append("HOT")
        if study in ("brand", "fillfactor"):
            heads.append("Table + indexes (MiB)")
        if study == "brand":
            heads.extend(["Full product", "Brand count"])
        rows = []
        for key in sorted(data[study]):
            arm = data[study][key]
            name = DESIGNS[arm["design"]][0]
            if study == "length":
                name += " · 96 bytes" if arm["variant"] == "short" else " · 5,120 bytes"
            elif study == "fillfactor":
                name += " · " + arm["variant"] + "%"
            values = [
                name,
                micros(median(arm["ns"]) / 1000),
                f"{arm['wal_bytes'] / calls / 1024:,.2f}",
            ]
            if study != "length":
                values.append(f"{arm['hot_updated'] / calls:.1%}")
            if study in ("brand", "fillfactor"):
                values.append(f"{arm['total_bytes'] / 2**20:.2f}")
            if study == "brand":
                values.extend(micros(median(arm[k]) / 1000) for k in ("point_ns", "count_ns"))
            rows.append(values)
        panels.append(table(title, heads, rows))
    return "".join(panels)


def split_updates(run):
    """Compare two request populations in the same closed-loop burst."""
    durations = defaultdict(list)
    with gzip.open(run["path"] / "service.csv.gz", "rt", newline="") as stream:
        for record in csv.DictReader(stream):
            if record["operation"] == "update":
                durations[record["design"], record["id"]].append(int(record["elapsed_ns"]))
    rows = []
    for d, (name, _) in DESIGNS.items():
        by_key = {key: times for (layout, key), times in durations.items() if layout == d}
        shared = max(by_key, key=lambda k: len(by_key[k]))
        hot = by_key.pop(shared)
        other = [x for times in by_key.values() for x in times]
        if len(hot) != len(other):
            raise ValueError("Shared key mix")

        def summary(values):
            ordered = sorted(values)
            return [micros(ordered[(p * len(ordered) - 1) // 100] / 1000) for p in (50, 99)]

        rows.append((name, *summary(hot), *summary(other)))
    return table(
        "Closed-loop review increments by target",
        ["Design", "Shared P50", "Shared P99", "Random P50", "Random P99"],
        rows,
    )


def service_panel(run):
    sections = []
    for mode in ("service", "paced"):
        study = run[mode]
        conf = study["config"]
        paced = mode == "paced"
        load = f"Paced at {conf['target_ops_s']:,} calls/s" if paced else "Closed loop"
        auto = "on" if conf["autovacuum"] else "off"
        sections.append(
            f"<h4>{load}</h4><p>{conf['clients']} clients × {conf['per_client']:,} calls each. "
            f"Autovacuum {auto}. GIN pending list limit {conf['gin_limit_kb']:,} kB"
            + (" (lowered for this test)." if conf["gin_limit_artificially_lowered"] else ".")
            + "</p>"
        )
        heads = ["Design", "Calls/s", "P50", "P95", "P99", "Update P99", "WAL (MiB)"]
        rows = []
        for d, (name, _) in DESIGNS.items():
            item = study["designs"][d]
            s = item["summary"]
            row = [
                name,
                f"{s['ops_s']:,.1f}",
                *(micros(s[p] / 1000) for p in ("p50_ns", "p95_ns", "p99_ns")),
                micros(s["by_operation"]["update"]["p99_ns"] / 1000),
                f"{item['wal_bytes'] / 2**20:,.2f}",
            ]
            if paced:
                row.extend(
                    [
                        micros(s["lag"]["p95_ns"] / 1000) if s["lag"]["p95_ns"] else "0 µs",
                        micros(s["scheduled_to_finish"]["p95_ns"] / 1000),
                        f"{s['late_one_period']:,}",
                        item["after"]["autovacuum_count"] - item["before"]["autovacuum_count"],
                    ]
                )
            rows.append(row)
        if paced:
            heads.extend(["Lag P95", "End-to-end P95", "Late calls", "Autovacuums"])
            sections.append(
                "<p>Lag measures delay before a scheduled call starts. End-to-end time includes that delay. Late calls started at least one client interval behind schedule. Autovacuums count recorded completions on the products table during the burst.</p>"
            )
        sections.append(table(f"{load} · observed throughput and call times", heads, rows))
        if not paced:
            sections.append(split_updates(run))
            sections.append(
                "<p>All clients incremented one shared row for half the updates. Other increments sampled random IDs. The shared row can be both heavily contended and frequently cached. These data cannot separate those effects.</p>"
            )
        gin = study["designs"]["gin"]
        sections.append(
            f"<p>After the burst, explicit GIN cleanup processed {gin['clean_pages']:,} pending pages in {micros(gin['clean_ns'] / 1000)}. VACUUM on that table took {micros(gin['vacuum_ns'] / 1000)}. Both fall outside the measured window.</p>"
        )
    return "".join(sections)


def diagnostics(run):
    data = run["study"]
    blocks = {
        (b["study"], b["design"], b["variant"]): micros(b["median_x2_ns"] / 2000)
        for b in data["blocks"]
    }
    cycles = data["blocks"][0]["cycles"]
    names = {d: name for d, (name, _) in DESIGNS.items()}
    names["directed"] = "Relational · directed"

    def results(title, specs, layouts=DESIGNS):
        rows = [
            (names[d], *(blocks.get((study, d, arm), "—") for _, study, arm in specs))
            for d in layouts
        ]
        return table(title, ["Design", *(label for label, _, _ in specs)], rows)

    sections = [
        f"<p>Each query block uses one warm pass and {cycles} timed pass{'es' if cycles > 1 else ''}. Cells show medians. A dash marks an untested combination. Single-probe counts have very few observations.</p>"
    ]
    sections.append(
        results(
            "Product lookup and ordered listings",
            [
                ("Full product", "point", "unprepared"),
                ("Generic plan", "point", "generic"),
                ("ID, title, price", "projection", "unprepared"),
                ("Brand page ≤ 20", "page", "rare"),
            ],
            names,
        )
    )
    sections.append(
        "<p>The generic plan reuses a prepared full-product query. The directed query uses the category to select a subtype. The brand page returns listing fields ordered by ID.</p>"
    )
    sections.append(
        results(
            "Counts by brand and warranty",
            [
                ("Brand 1", "brand", "popular"),
                ("Rare brand", "brand", "rare"),
                ("Absent brand", "brand", "absent"),
                ("Apparel · 12 mo", "warranty", "common"),
                ("Apparel · 60 mo", "warranty", "rare"),
            ],
        )
    )
    sections.append(
        results(
            "Brand counts with the alternate operator",
            [
                ("Brand 1", "operator", "popular"),
                ("Rare brand", "operator", "rare"),
                ("Absent brand", "operator", "absent"),
            ],
            ("plain", "gin", "expr"),
        )
    )
    sections.append(
        "<p>Plain JSONB and GIN switch from containment to scalar equality. JSONB with expression indexes switches to containment.</p>"
    )
    sections.append(
        results(
            "Price windows starting at 5,000 cents",
            [("100 cents", "price", "100"), ("2,500 cents", "price", "2500")],
        )
    )
    sections.append(
        results(
            "Category counts and alternate predicates",
            [
                ("Sports", "category", "sports"),
                ("Alternate sports", "category_alt", "sports"),
                ("Apparel", "category", "apparel"),
                ("Alternate apparel", "category_alt", "apparel"),
                ("Alternate 12 mo", "warranty_alt", "common"),
                ("Alternate 60 mo", "warranty_alt", "rare"),
            ],
            ("plain", "gin", "expr"),
        )
    )
    indexes = {r["design"]: r for r in data["indexes"] if "connector_idx" in r["sql"]}
    rows = []
    for d in DESIGNS:
        info = indexes.get(d)
        rows.append(
            (
                names[d],
                blocks["connector", d, "before"],
                blocks["connector", d, "after"],
                micros(info["build_ns"] / 1000) if info else "—",
                f"{info['main_bytes'] / 2**20:,.2f}" if info else "—",
            )
        )
    sections.append(
        table(
            "USB-C counts before and after indexing",
            ["Design", "Before", "After", "Index build", "Index MiB"],
            rows,
        )
    )
    sections.append(
        "<p>Plain JSONB gained a document GIN index. The existing GIN design stayed unchanged. Other layouts gained a connector B-tree. Sizes cover each new index’s main fork.</p>"
    )
    rows = []
    plans = {b["variant"]: b["plan"]["Plan"] for b in data["blocks"] if b["study"] == "coverage"}

    def access(key):
        node = next(p for p in verify.nodes(plans[key]) if p.get("Relation Name") == "products")
        return node["Node Type"] + (
            f" · {node['Heap Fetches']} heap fetches" if "Heap Fetches" in node else ""
        )

    for state in ("clean", "dirty", "vacuumed"):
        visibility = data["visibility"][state]
        visible = visibility["all_visible"]
        rows.append(
            (
                state.capitalize(),
                f"{visible / visibility['pages']:.1%}" if visible is not None else "—",
                *(
                    blocks["coverage", "generated", f"{state}:{key}:{flag}"]
                    + " · "
                    + access(f"{state}:{key}:{flag}")
                    for key in ("column", "expression")
                    for flag in ("on", "off")
                ),
            )
        )
    sections.append(
        table(
            "Brand count on one table with both indexes",
            [
                "Stage",
                "All-visible pages",
                "Typed · on",
                "Typed · off",
                "Expression · on",
                "Expression · off",
            ],
            rows,
        )
    )
    sections.append(
        "<p>On allows index-only scans. Off disables them. The dirty phase rewrote every hundredth row before the final vacuum. The plan in the query experiment file shows which scan PostgreSQL chose.</p>"
    )
    sections.append(
        "<h4>First call after warmup</h4><p>Each pair shows the median first call and the median for the same probe one pass later. Python ran garbage collection before warmup, between warmup and timing, or before warmup with a 3 ms pause after it.</p>"
    )
    samples = defaultdict(list)
    for block in run["startup"]:
        events = block["events"]
        samples[block["task"], block["design"], block["arm"]].append(
            (events[0][3], events[len(events) // 2][3])
        )
    for w in ("point", "selective"):
        rows = []
        for d in DESIGNS:
            if (w, d, "before") not in samples:
                continue
            row = [names[d]]
            for arm in ("before", "between", "idle"):
                series = zip(*samples[w, d, arm], strict=True)
                row.append(" / ".join(micros(median(group) / 1000) for group in series))
            rows.append(row)
        sections.append(table(WORKLOADS[w][0], ["Design", "Before", "Between", "Pause"], rows))
    return "".join(sections)


def _base(folder, target):
    return escape(quote(os.path.relpath(folder, target))) + "/"


def page_evidence(run):
    entry = next(b for b in run["study"]["blocks"] if b["study"] == "page" and b["design"] == "gin")
    root = entry["plan"]["Plan"]
    scan = next(a for a in verify.nodes(root) if a.get("Relation Name") == "products")
    return (
        json.loads(entry["probes"][0][0])["brand"],
        entry["sha256"],
        entry["median_x2_ns"] / 2000,
        lt.path(entry["plan"]),
        scan["Plan Rows"],
        scan.get("Rows Removed by Filter", 0),
    )


def listing_panel(folder, target, runs):
    data = verify_listings.series(folder)
    if len(runs) != 3 or any(r is None for r in runs):
        raise ValueError("Supply both core runs and the seed variation for listings")
    for item, run in zip(data, runs, strict=True):
        verify_listings.compare_core(run["path"], item)
    first, second = map(page_evidence, runs[:2])
    if first[:2] != second[:2]:
        raise ValueError("Different GIN page responses")
    base = _base(folder, target)
    rows = []
    for i, (_, _, us, index, estimate, filtered) in enumerate((first, second), 1):
        rows.append((f"Run {i}", micros(us), index, f"{estimate:,}", f"{filtered:,}"))
    chunks = [
        '<details id="listings"><summary>'
        + icon("db")
        + "Ordered pages and stored responses <small>Separate million-product builds</small>"
        + icon("down")
        + "</summary>",
        f"<p>The same GIN query returned the same first 20 listings for brand {first[0]}. The two medians differed by a factor of {max(first[2], second[2]) / min(first[2], second[2]):.1f}. Each came from only three calls. Separate plan replays show a possible explanation. They do not identify the plan for an individual timed call.</p>",
        table(
            "Original page diagnostic",
            ["Build", "Median", "Replay index", "Scan estimate", "Rows filtered out"],
            rows,
        ),
        "<p>The follow-up returned ID, title and price in ID order with a limit of 20. Both GIN and plain JSONB use containment. The ordered document layouts compare an extracted integer against a B-tree on brand and ID. The typed layouts keep the other three indexes. The ordered key replaces their brand-only index. The covering version also stores title and price.</p>",
        "<p>The stored response is an extra JSONB copy on the typed row. A trigger rebuilds it on every insert or update. All layouts serve identical full JSON. Each new build used eight trials with matching inputs. Rare pages cover five low-frequency brands. Brand 1 is measured separately.</p>",
        "<p>¹ Index sizes count user index main forks and exclude TOAST indexes. Totals include all table and index forks. Setup ran in fixed order. Write timings cover short bursts on fresh copies. Cluster WAL includes full-page images.</p>",
        "<p>After timing, each statistics cycle ran ANALYZE on two unchanged tables. The mixed table has both GIN and an ordered B-tree. A custom plan uses each parameter value. A generic plan is shared. Each prepared statement received a warm pass, a timed pass and a separate plan replay. Interior hits count sampled histogram entries with that brand, excluding endpoints. The count estimate refers to the scan below the aggregate. Page replays can stop early.</p>",
    ]
    for i, (name, item) in enumerate(zip(lt.SLOTS, data, strict=True)):
        title = ("Matched build 1", "Matched build 2", "Different seeds")[i]
        chunks.append(
            f"<h3>{title}</h3><p>Catalog seed {item['seed']} · Trace seed {item['trace_seed']} · One-minute host load at start and finish {item['load']['load'][0]:.1f} and {item['end_load']['load'][0]:.1f}. Host conditions also varied.</p>"
        )
        chunks.append(lt.listing_tables(item, table, micros))
        chunks.append(lt.sampling_tables(item, table, micros))
        chunks.append(
            f'<div class="links"><a href="{base}{name}/evidence.json.gz">Samples, SQL, plans and histograms</a><a href="{base}{name}/preflight.json">Configuration</a></div>'
        )
    return "".join(chunks) + "</details>"


def matched_updates(folder, target):
    data = review_updates.validate(folder)
    base = _base(folder, target)
    rows = []
    cells = defaultdict(list)
    for r in data["arms"]:
        cells[r["length"], r["fillfactor"], r["warranty"], r["design"]].append(r)
    for (n, f, w, d), arms in sorted(cells.items()):

        def pair(key, scale=1, arms=arms):
            return " / ".join(f"{r[key] / scale:,.2f}" if scale != 1 else str(r[key]) for r in arms)

        rows.append(
            (
                "Typed" if d == "hot" else "JSONB",
                n,
                f,
                "Yes" if w else "No",
                " / ".join(micros(r["median_us"]) for r in arms),
                pair("hot_updated"),
                pair("new_page"),
                pair("toast_inserted"),
                pair("wal_bytes", 1024 * len(data["ids"])),
            )
        )
    return (
        '<details id="length"><summary>'
        + icon("timer")
        + "Matched review increments <small>Separate 4,096-product test</small>"
        + icon("down")
        + "</summary>"
        "<p>Both hybrids incremented the same 256 IDs in the same order. Only description length, review storage, fillfactor and the warranty index varied. The second pass reversed the order of the 16 fresh tables. Each cell gives pass one / pass two. The warranty expression indexes a path in the JSONB attributes. Lower fillfactor reserves more room on each heap page.</p>"
        "<p>HOT counts heap-only updates. TOAST counts new out-of-line chunks. WAL measures cluster log bytes per increment. These compact tables had no explicit checkpoint before measurement. Compare within this study only.</p>"
        + table(
            "Two passes per configuration",
            [
                "Reviews",
                "Bytes",
                "Fillfactor",
                "Warranty index",
                "Median",
                "HOT / 256",
                "Page moves",
                "TOAST chunks",
                "WAL KiB",
            ],
            rows,
        )
        + f'<div class="links"><a href="{base}review_updates.json">Raw timings and counters</a><a href="{base}preflight.json">Protocol and configuration</a></div></details>'
    )


def maintenance_panel(folder, target):
    data = verify.maintenance(folder)
    base = _base(folder, target)
    rows = []
    for i, arm in enumerate(data["arms"], 1):
        m = arm["measured"]
        summary = m["summary"]
        rows.append(
            (
                f"{i} · {DESIGNS[arm['design']][0]}",
                f"{summary['elapsed_ns'] / 1e9:.2f}",
                f"{summary['ops_s']:,.0f}",
                micros(summary["p99_ns"] / 1000),
                micros(summary["max_ns"] / 1000),
                f"{m['wal_bytes'] / 2**20:.1f}",
                str(m["autovacuums"]),
            )
        )
    return (
        '<details id="maintenance"><summary>Background maintenance <small>Separate 50,000-product test</small>'
        + icon("down")
        + "</summary>"
        "<p>Two clients warmed each clone with 10,000 calls combined. Two new clients then made 160,000 calls on that same live database. Each client’s batches of 20 calls included eight full reads from a reserved pool, two five-ID lists and ten review increments. Five increments targeted one shared row. No query searched via GIN.</p>"
        "<p>Autovacuum used a one-second launcher interval and a 5% vacuum scale factor. GIN kept its normal 4 MiB limit. Only GIN had pending-list sampling. WAL covers the cluster. Short observation windows cannot establish equilibrium or explain individual latency spikes.</p>"
        + table(
            "Measured window after warmup",
            ["Order · layout", "Seconds", "Calls/s", "P99", "Maximum", "WAL MiB", "Autovacuums"],
            rows,
        )
        + f'<div class="links"><a href="{base}manifest.json">Intervals and maintenance</a><a href="{base}calls.csv.gz">Raw calls</a><a href="{base}preflight.json">Configuration</a></div></details>'
    )


def render(run, repeat=None, variation=None, sustained=None, listings=None, updates=None):
    """Validate all inputs before publishing anything. Never write into a repeat."""

    def folder(item):
        return Path(item["path"] if isinstance(item, dict) else item)

    primary = folder(run)
    if variation is not None:
        if repeat is None:
            raise ValueError("Seed variation requires a pair of matched runs")
        verify.variation(primary, folder(repeat), folder(variation))
    elif repeat is not None:
        verify.compare(primary, folder(repeat))
    for folder_path in [primary] + ([folder(variation)] if variation is not None else []):
        for name in ("report.html", "matrix.svg", "share.svg"):
            dest = folder_path / name
            if dest.is_symlink() or (
                dest.exists() and (not dest.is_file() or dest.stat().st_nlink != 1)
            ):
                raise ValueError(f"Unsafe report destination {dest}")
    first = load(primary)
    second = load(folder(repeat)) if repeat is not None else None
    separate = load(folder(variation)) if variation is not None else None
    panel = maintenance_panel(Path(sustained), primary) if sustained else ""
    if listings:
        panel += listing_panel(Path(listings), primary, [first, second, separate])
    if updates:
        panel += matched_updates(Path(updates), primary)
    if separate:
        _render(separate, seed_study=True)
    _render(first, second, separate, maintenance=panel)


def _render(run, repeat=None, variation=None, seed_study=False, maintenance=""):
    runs = [run, repeat] if repeat else [run]
    target = run["path"]
    project = Path(__file__).resolve().parent
    source = project / "presentation"
    template = (source / "report.html.in").read_text(encoding="utf-8")
    meta = run["meta"]
    switches = (
        """<div class="switch" role="group" aria-label="Run">
    <button type="button" data-run="0" aria-pressed="true">Run 1</button>
    <button type="button" data-run="1" aria-pressed="false">Run 2</button>
    <button type="button" data-run="compare" aria-pressed="false">Compare</button></div>"""
        if repeat
        else "<span>Run 1</span>"
    )
    parts = {
        "REPO": _base(project, target).removesuffix("/"),
        "DESIGNS": str(len(DESIGNS)),
        "SERVICE": "",
        "MAINTENANCE": maintenance,
        "COST": "",
        "DIAGNOSTICS": "",
        "SEEDS": seed_study_panel(runs, variation),
        "RUNS": str(len(runs)),
        "SWITCH": switches,
        "TRIALS": str(meta["trials"]),
        "COUNT": f"{sum(s['n'] for r in runs for s in r['stats'].values()):,}",
        "MODE": ("Smoke test · " if meta["smoke"] else "")
        + ("Seed variation · " if seed_study else ""),
        "POP": population(run),
        "VERSION": escape(version(run)),
        "SCOPE": large_scope(run),
        "REPLICATION": replication(runs),
        "LICENSE": escape(notices()),
        "TABS": "".join(
            f'<button type="button" data-task="{w}" aria-pressed="{str(w == "point").lower()}">{label}</button>'
            for w, (label, _) in WORKLOADS.items()
        ),
        "BOARDS": "",
        "SQL": "",
        "TIMINGS": "",
        "STORAGE": "",
        "LINKS": "",
    }
    for i, data in enumerate(runs):
        base = _base(data["path"], target)
        hidden = "hidden" if i else ""
        for w in WORKLOADS:
            parts["BOARDS"] += ranking([data], w, i)
            sql, trials = supporting(data, w, base)
            for key, body in (("SQL", sql), ("TIMINGS", trials)):
                visible = "" if w == "point" and not i else "hidden"
                parts[key] += (
                    f'<div data-set="{i}" data-work="{w}" {visible}><h3>Run {i + 1} · {WORKLOADS[w][0]}</h3>{body}</div>'
                )
        parts["STORAGE"] += (
            f'<div data-set="{i}" {hidden}><h3>Run {i + 1}</h3>{storage_table(data)}</div>'
        )
        for key, body in (
            ("COST", write_cost(data) + write_experiments(data)),
            ("SERVICE", service_panel(data)),
            ("DIAGNOSTICS", diagnostics(data)),
        ):
            parts[key] += f'<div data-set="{i}" {hidden}><h3>Run {i + 1}</h3>{body}</div>'
        m = data["meta"]
        host = escape(
            f"{m['run_id'][:8]} · {m['cpu']} · {m['memory'] / 2**30:g} GiB RAM · Catalog seed {m['seed']} · Trace seed {m['trace_seed']}"
        )
        parts["LINKS"] += (
            f'<h3>Run {i + 1}</h3><p>{host}</p><div class="links">{evidence(base)}</div>'
        )
    if repeat:
        parts["BOARDS"] += "".join(ranking(runs, w, 0) for w in WORKLOADS)
    share = share_chart(run, repeat)
    parts["SHARE"] = escape(share)
    matrix = matrix_chart(runs)
    parts["MATRIX"] = escape(matrix)
    for token, value in (
        ("FONTS", fonts()),
        ("STYLE", (source / "edition.css").read_text()),
        ("SCRIPT", (source / "edition.js").read_text()),
    ):
        template = template.replace(f"/*@@{token}@@*/", value)
    for key in ICONS:
        template = template.replace(f"@@icon-{key}@@", icon(key))
    for key, value in parts.items():
        template = template.replace(f"@@{key}@@", value)
    for name, content in {
        "report.html": "\n".join(line.rstrip() for line in template.splitlines()) + "\n",
        "share.svg": share,
        "matrix.svg": matrix,
    }.items():
        (target / name).write_text(content, encoding="utf-8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path)
    cli.add_argument("repeat", type=Path, nargs="?")
    cli.add_argument("--variation", type=Path, help="Additional run with different seeds")
    cli.add_argument("--sustained", type=Path, help="Separate background maintenance study")
    cli.add_argument("--listings", type=Path, help="Folder with three separate ordered-page builds")
    cli.add_argument("--updates", type=Path, help="Matched review updates")
    args = cli.parse_args()
    render(args.run, args.repeat, args.variation, args.sustained, args.listings, args.updates)
