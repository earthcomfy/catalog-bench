"""Offline checks for ordered listings and the statistics sampling experiment."""

import argparse
import gzip
import json
import re
from datetime import datetime
from functools import lru_cache
from hashlib import md5
from pathlib import Path
from uuid import UUID

import evidence
import listings as experiment
import verify
import workloads as w
from verify import require

NAMES = ("primary", "repeat", "variation")
FROZEN = [
    "protocol",
    "revision",
    "run_id",
    "started",
    "slot",
    "seed",
    "trace_seed",
    "smoke",
    "rows",
    "trials",
]


def hashes(values, size):
    require(len(values) == size and all(re.fullmatch("[0-9a-f]{64}", x) for x in values), "hashes")


def times(values, size, minimum=1):
    require(len(values) == size and all(type(x) is int and x >= minimum for x in values), "clock")


def inputs(folder, m):
    require(not (folder / "failure.json").exists(), "failed collection")
    require(verify.read(folder / "preflight.json") == {k: m[k] for k in FROZEN}, "preflight")
    require(
        m["protocol"] == experiment.VERSION and m["revision"] == experiment.revision(), "source"
    )
    require(
        UUID(m["run_id"]).version == 4
        and datetime.fromisoformat(m["finished"]) > datetime.fromisoformat(m["started"]),
        "identity",
    )
    require(type(m["slot"]) is int and 1 <= m["slot"] <= 3, "slot")
    require((m["seed"], m["trace_seed"]) == experiment.FULL_SEEDS[m["slot"] - 1], "seed pair")
    size = (10000, 2) if m["smoke"] else (1000000, 8)
    require(type(m["smoke"]) is bool and (m["rows"], m["trials"]) == size, "configuration")
    require("17.12" in m["postgres"] and m["psycopg"] == "3.2.9", "versions")
    require(verify.SETTINGS.items() <= m["settings"].items(), "server settings")
    require(
        evidence.identity(m["traces"]) == evidence.identity(verify.expected_trace(m)),
        "seeded trace",
    )
    hashes([m["catalog"]], 1)
    hashes(m["point_sha256"], len(m["traces"]["point"]))


def compare_core(folder, m):
    core = verify.provenance(folder)
    for k in ("seed", "trace_seed", "rows", "trials", "smoke", "platform", "python", "postgres"):
        require(m[k] == core[k], "core " + k)
    for k in ("cpu", "memory", "os_version"):
        require(m["hardware"].get(k) == core.get(k), "core " + k)
    require(m["settings"] == verify.read(folder / "settings.json"), "core settings")
    require(m["traces"] == verify.read(folder / "traces.json"), "core traces")
    checks = verify.read(folder / "checks.json")
    require(
        m["catalog"] == core["checksums"]["catalog"] == checks["canonical"]["source"],
        "core catalog",
    )
    require(m["point_sha256"] == checks["proofs"]["source"]["point"], "core point reads")
    require(
        [p["count"] for p in m["pages"][:-1]] == checks["reads"]["gin"]["selective"], "core counts"
    )
    for b in m["blocks"]:
        if b["task"] in w.WRITES:
            batch = checks["writes"][f"{b['task']}-{b['trial']}"]
            require(
                b["canonical_digest"] == batch[experiment.BASE[b["design"]]]["sha256"], "core write"
            )


@lru_cache(maxsize=4)
def first_pages(seed, n, brands):
    """Replay only the generator fields needed to identify the first 20 results."""
    rows = {b: [] for b in brands}
    pending = set(brands)
    for i in range(1, n + 1):
        b = md5(f"{seed}:{i}".encode(), usedforsecurity=False).digest()
        brand = 1 + int.from_bytes(b[1:3], "big") % (16 if b[3] < 51 else 4096)
        if brand not in pending:
            continue
        category = sum(b[0] >= threshold for threshold in (108, 180, 231))
        item = ("shirt", "adapter", "shelf", "pack")[category]
        adjective = ("Classic", "Studio", "Everyday", "Pro", "Light", "Essential")[b[9] % 6]
        scale = (15000, 99000, 50000, 29000)[category]
        price = 500 + int.from_bytes(b[4:6], "big") * scale // 65536
        rows[brand].append([i, f"{adjective} {item} {i}", price])
        if len(rows[brand]) == 20:
            pending.remove(brand)
            if not pending:
                break
    return [rows[b] for b in brands]


def inventory(m, d):
    s = m["storage"][d]
    statements = list(experiment.setup(d, m["rows"]))
    require([sql for sql, _ in s["build"]] == statements, "build SQL")
    times([ns for _, ns in s["build"]], len(statements))
    names = {"products_pkey"} | {q.split()[2] for q in statements if q.startswith("CREATE INDEX")}
    require([x[0] for x in s["indexes"]] == sorted(names), "indexes")
    sizes = [size for _, size, _ in s["indexes"]]
    require(min(sizes) > 0 and s["total"] > sum(sizes), "storage")
    for name, _, definition in s["indexes"]:
        if name == "ordered_idx":
            keys = (
                "(brand, id)"
                if d in ("typed", "cover")
                else "((((doc ->> 'brand'::text))::integer), id)"
            )
            include = " INCLUDE (title, price)" if d == "cover" else ""
            sql = f"CREATE INDEX ordered_idx ON {d}.products USING btree {keys}{include}"
        else:
            sql = verify.index_definition({"index": name, "design": d, "relation": "products"})
        require(definition == sql, "index definition")
    return names


def blocks(m, trace, pages):
    proofs = {**m["proofs"], "page": [experiment.digest(rows) for rows in pages]}
    require(set(m["proofs"]) == {"point", *w.WRITES}, "proof coverage")
    for task in proofs:
        hashes(proofs[task], len(trace[task]))
    seen = {}
    schedule = experiment.orders(m["trace_seed"], m["trials"], trace)
    for b, expected in zip(m["blocks"], schedule, strict=True):
        task, trial, _, _, ids = expected
        require(
            tuple(b[k] for k in ("task", "trial", "position", "design", "probes")) == expected,
            "schedule",
        )
        n = len(ids)
        times(b["ns"], n)
        times(b["gap_ns"], n, 0)
        require(b["proofs"] == proofs[task], "block proofs")
        hashes([b["sha256"]], 1)
        if task == "page":
            require(b["sha256"] == evidence.identity([pages[i - 1] for i in ids]), "page digest")
        elif task == "point":
            require(seen.setdefault((task, trial), b["sha256"]) == b["sha256"], "point digest")
        else:
            pair = (b["sha256"], b["canonical_digest"])
            hashes(pair, 2)
            require(seen.setdefault(task, pair) == pair, "write digest")
            c = b["counters"]
            require(
                c["wal_bytes"] > 0
                and (c["inserted"], c["updated"]) == ((n, 0) if task == "insert" else (0, n))
                and min(c["hot"], c["new_page"]) >= 0
                and c["hot"] + c["new_page"] <= c["updated"],
                "write counters",
            )


def plan(doc, d, task, sql, params, count, indexes, generic=False):
    root = doc["Plan"]
    nodes = list(verify.nodes(root))
    require(
        root["Actual Loops"] == 1
        and root["Actual Rows"] == (min(count, 20) if task == "page" else 1)
        and doc["Execution Time"] >= 0
        and "Shared Hit Blocks" in root
        and "WAL Bytes" in root,
        "plan execution",
    )
    targets = [(x["Schema"], x["Relation Name"]) for x in nodes if "Relation Name" in x]
    require(
        targets == [(d, "products")]
        and all(x["Index Name"] in indexes[d] for x in nodes if "Index Name" in x),
        "plan target",
    )
    for node in nodes:
        name = node.get("Index Name")
        condition = node.get("Index Cond", "")
        if name == "document_idx":
            require(
                node["Node Type"] == "Bitmap Index Scan" and "@>" in condition,
                "incompatible GIN access",
            )
        elif name == "ordered_idx":
            require(
                "@>" not in condition and ("brand" in condition or not condition),
                "incompatible ordered access",
            )
        elif name == "products_pkey":
            require(not condition or "products.id" in condition, "incompatible primary key access")
    if task == "page":
        require(root["Node Type"] == "Limit" and len(root["Output"]) == 3, "page plan")
    if task == "count":
        require(
            root["Node Type"] == "Aggregate" and root["Plans"][0]["Actual Rows"] == count,
            "count plan",
        )
    if generic:
        field = "((products.doc ->> 'brand'::text))::integer"
        expr = (
            "(products.doc @> $1)"
            if "@>" in sql
            else f"({field} = (($1 ->> 'brand'::text))::integer)"
        )
        predicates = {
            x[k] for x in nodes for k in ("Filter", "Index Cond", "Recheck Cond") if k in x
        }
        require(predicates == {expr}, "generic predicate")
    else:
        probe = "point" if task == "point" else "selective"
        require(
            verify.plan_predicates(root, experiment.BASE[d], probe, sql, params), "plan predicate"
        )


def samples(m, trace, indexes, pages, brands):
    probes = [*trace["page"], [json.dumps({"brand": 4097})]]
    counts = [p["count"] for p in m["pages"]] + [0]
    expected = evidence.identity([*pages, []])
    schedule = experiment.resampling(m["trace_seed"], m["smoke"])
    for sample, (i, arms) in zip(m["resampling"], schedule, strict=True):
        require(sample["iteration"] == i, "iteration")
        require(
            set(sample["analyze_ns"]) == set(sample["histograms"]) == {"gin", "mixed"},
            "sample coverage",
        )
        times(sample["analyze_ns"].values(), 2)
        for h in sample["histograms"].values():
            bounds = h["brands"]
            require(
                len(bounds) == 201
                and all(type(x) is int and 1 <= x <= 4096 for x in bounds)
                and h["null_frac"] == 0
                and h["distinct"] == -1
                and h["mcv_freqs"] is None,
                "histogram",
            )
            require(
                h["interior"] == [bounds[1:-1].count(b) for b in (*brands, 4097)], "histogram hits"
            )
        for doc, p, count in zip(sample["count_plans"], probes, counts, strict=True):
            plan(doc, "gin", "count", w.sql("gin", "selective"), p, count, indexes)
        for b, (d, kind, mode) in zip(sample["blocks"], arms, strict=True):
            require((b["design"], b["predicate"], b["mode"]) == (d, kind, mode), "arm order")
            require(
                b["sql"] == experiment.query(d, "page", kind) and b["sha256"] == expected,
                "prepared query",
            )
            require(
                b[mode] == 3 * len(probes) and b["custom"] + b["generic"] == b[mode], "plan mode"
            )
            times(b["ns"], len(probes))
            for doc, p, count in zip(b["plans"], probes, counts, strict=True):
                plan(doc, d, "page", b["sql"], p, count, indexes, mode == "generic")


def validate(folder, core=None):
    folder = Path(folder)
    with gzip.open(folder / "evidence.json.gz", "rt") as stream:
        m = json.load(stream)
    seal = m.pop("seal")
    require(evidence.identity(m) == seal, "collection seal")
    m["seal"] = seal
    inputs(folder, m)
    trace = experiment.requests(m["traces"])
    brands = tuple(json.loads(p[0])["brand"] for p in trace["page"])
    pages = [p["rows"] for p in m["pages"]]
    require(pages == first_pages(m["seed"], m["rows"], brands), "ordered page")
    for p in m["pages"]:
        require(0 < p["count"] <= m["rows"] and len(p["rows"]) == min(20, p["count"]), "page size")
    require(set(m["plans"]) == set(m["storage"]) == set(experiment.BASE), "designs")
    require(
        m["sql"]
        == {d: {t: experiment.query(d, t) for t in experiment.TASKS} for d in experiment.BASE},
        "SQL",
    )
    indexes = {d: inventory(m, d) for d in experiment.BASE}
    blocks(m, trace, pages)
    for d, group in m["plans"].items():
        require(set(group) == {"point", "page"}, "plan coverage")
        (point,) = group["point"]
        plan(point, d, "point", m["sql"][d]["point"], trace["point"][0], 1, indexes)
        for doc, p, page in zip(group["page"], trace["page"], m["pages"], strict=True):
            plan(doc, d, "page", m["sql"][d]["page"], p, page["count"], indexes)
    samples(m, trace, indexes, pages, brands)
    if core is not None:
        compare_core(Path(core), m)
    return m


def series(folder):
    folder = Path(folder)
    core = (
        folder.parent
        if any((folder.parent / name / "manifest.json").exists() for name in NAMES)
        else None
    )
    data = [validate(folder / name, core / name if core else None) for name in NAMES]
    for key in ("run_id", "started"):
        require(len({m[key] for m in data}) == 3, "duplicate " + key)
    require([m["slot"] for m in data] == [1, 2, 3], "slot order")
    for key in ("smoke", "platform", "python", "hardware", "postgres", "settings"):
        require(all(m[key] == data[0][key] for m in data), "different " + key)
    for key in ("catalog", "traces", "pages", "proofs", "point_sha256"):
        require(data[0][key] == data[1][key] != data[2][key], "replication " + key)
    for field in ("blocks", "resampling"):
        streams = set()
        for m in data:
            groups = [m] if field == "blocks" else m["resampling"]
            streams.add(tuple(ns for g in groups for b in g["blocks"] for ns in b["ns"]))
        require(len(streams) == 3, "duplicate stream")
    return data


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    runs = (
        [validate(args.folder)]
        if (args.folder / "evidence.json.gz").exists()
        else series(args.folder)
    )
    print(sum(len(m["blocks"]) for m in runs), "listing blocks verified")
