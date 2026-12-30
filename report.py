"""Generate an offline HTML report and shareable figure from completed runs."""

import argparse
import csv
import json
import math
import os
from collections import defaultdict
from html import escape
from pathlib import Path
from statistics import median

from presentation import DESIGNS, ICONS, WORKLOADS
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
    def read(name):
        return json.loads((path / name).read_text(encoding="utf-8"))

    manifest = read("manifest.json")
    sql = read("sql.json")
    checks = read("checks.json")
    groups = defaultdict(lambda: defaultdict(list))
    for row in read_csv(path / "samples.csv"):
        value = float(row["us"])
        if not (math.isfinite(value) and value > 0):
            raise ValueError(f"Invalid timing {row}")
        groups[row["design"], row["workload"]][int(row["trial"])].append(value)
    if set(groups) != {(d, w) for d in DESIGNS for w in WORKLOADS}:
        raise ValueError("Incomplete or unexpected workload matrix")
    stats, trial_values = {}, {}
    for w in WORKLOADS:
        counts = [{t: len(v) for t, v in groups[d, w].items()} for d in DESIGNS]
        if any(c != counts[0] for c in counts):
            raise ValueError(f"Unmatched sample counts in {w}")
        for d in DESIGNS:
            trials = groups[d, w]
            values = sorted(x for trial in trials.values() for x in trial)
            mids = [median(trials[t]) for t in sorted(trials)]
            trial_values[d, w] = mids
            n = len(values)
            stats[d, w] = {
                "design": d,
                "workload": w,
                "n": n,
                "trials": len(mids),
                "median_us": median(values),
                "p95_us": values[math.ceil(0.95 * n) - 1] if n >= 100 else "",
                "trial_min_us": min(mids),
                "trial_max_us": max(mids),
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
        "order": read("order.json"),
    }


def summarize(run):
    records = list(run["stats"].values())
    with (run["path"] / "summary.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=records[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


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
        vals = "".join(f"<span>{v / 2**20:,.1f}</span>" for v in row)
        chunks.append(
            f'<div class="store"><span>{name}</span><span class="bar">{bars}</span>'
            f"{vals}<b>{sum(row) / 2**20:,.1f}</b></div>"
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


def validate_pair(first, second):
    if any(first["meta"][k] != second["meta"][k] for k in ("rows", "seed")):
        raise ValueError("Refusing comparison of different populations")
    if not first["meta"]["checksums"] or first["meta"]["checksums"] != second["meta"]["checksums"]:
        raise ValueError("Mismatched or missing catalog and trace digests")
    if first["checks"] != second["checks"]:
        raise ValueError("Mismatched correctness checks")
    if first["order"] != second["order"] or first["sql"] != second["sql"]:
        raise ValueError("Runs must use identical execution orders and queries")


def icon(key):
    return f'<svg aria-hidden="true" viewBox="0 0 24 24"><path d="{ICONS[key]}"/></svg>'


def rate(ratio):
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
                f'<div class="speed{win}" data-label="{prefix}"><span class="track"><i style="--width:{ratio * 100:.8f}%"></i></span><span>{rate(ratio)}</span></div>'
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
        "Run 1 above, Run 2 below. Each run has its own baseline. Positive changes mean higher latency."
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
        f"<p>{WORKLOADS[w][1]}</p><p>Representative plans use the first parameter set outside the timed trials.</p>"
    ]
    trials = []
    for d in ranks(run, w):
        name = DESIGNS[d][0]
        lines = "\n".join(plan_lines(run["plans"][d, w]))
        queries.append(
            f'<h4>{name} · <a href="{base}plans/{d}-{w}.json">Full plan</a></h4>'
            f"<pre>{escape(run['sql'][d][w].strip())}</pre><pre>{escape(lines)}</pre>"
        )
        if w in run["controls"].get(d, {}):
            queries.append(
                f'<a href="{base}plans/{d}-{w}-control.json">Alternate operator plan</a>'
            )
        values = run["trial_values"][d, w]
        stats = run["stats"][d, w]
        series = " · ".join(map(micros, values))
        trials.append(
            f'<div class="series"><b>{name}</b><span>{series}</span>'
            f"<small>Median {micros(stats['median_us'])} · P95 {micros(stats['p95_us'])} · Range {micros(min(values))} to {micros(max(values))}</small></div>"
        )
    if w in ("selective", "broad", "nested", "range"):
        counts = run["checks"]["reads"]["rel"][w]
        queries.append("<h4>Parameters and order</h4>")
        for i, params in enumerate(run["trace"][w], 1):
            values = escape(", ".join(map(str, params)))
            queries.append(f"<p>Query {i} · {values} · {counts[i - 1]:,} matches</p>")
        for block in run["order"]["blocks"]:
            if block["design"] == "rel" and block["workload"] == w:
                order = " → ".join(map(str, block["timed"]))
                queries.append(f"<p>Trial {block['trial']} · {order}</p>")
    return "".join(queries), "".join(trials)


def replication(runs):
    if len(runs) < 2:
        return ""
    changes = [
        abs(100 * (mid(runs[1], d, w) / mid(runs[0], d, w) - 1)) for d in DESIGNS for w in WORKLOADS
    ]
    note = (
        f"The median absolute change across {len(changes)} comparisons was {median(changes):.2f}%."
    )
    if all(reversed_order(r) for r in runs):
        count, n = reversal_count(runs)
        note += f" Full product lookups and brand counts ranked the designs in reverse order by pooled median in both runs. The reversal held in {count} of {n} trial pairs matched by trial number."
    return f"<h3>Across runs</h3><p>{note} Load and cache state can affect timings.</p>"


def render(run, repeat=None):
    if repeat:
        validate_pair(run, repeat)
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
        "REPO": escape(os.path.relpath(project, target)),
        "RUNS": str(len(runs)),
        "SWITCH": switches,
        "TRIALS": str(meta["trials"]),
        "COUNT": f"{sum(s['n'] for r in runs for s in r['stats'].values()):,}",
        "MODE": "Smoke test · " if meta["smoke"] else "",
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
        summarize(data)
        base = escape(os.path.relpath(data["path"], target)) + "/"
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
        m = data["meta"]
        host = escape(f"{m['cpu']} · {m['memory'] / 2**30:g} GiB RAM · Seed {m['seed']}")
        parts["LINKS"] += (
            f'<h3>Run {i + 1}</h3><p>{host}</p><div class="links">{evidence(base)}</div>'
        )
    if repeat:
        parts["BOARDS"] += "".join(ranking(runs, w, 0) for w in WORKLOADS)
    share = share_chart(run)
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
    args = cli.parse_args()
    render(load(args.run), load(args.repeat) if args.repeat else None)
