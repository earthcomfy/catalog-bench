"""Verify benchmark results offline without starting PostgreSQL."""

import argparse
import csv
import json
import random
import re
from datetime import datetime
from hashlib import md5, sha256
from pathlib import Path
from statistics import median
from uuid import UUID

import controls as studies
import evidence
import extras
import model
import schedule
import service
import startup
import sustain
import workloads as w


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def expected_trace(m):
    """Replay protocol v3 independently, using only the two seeds and catalog size.

    The first note IDs and sampled brands depend on the catalog. Only their
    generator bytes are needed here. This does not recheck the full data load.
    """
    rng = random.Random(m["trace_seed"])
    n = m["rows"]
    size, scans = (10, 2) if m["smoke"] else (100, 5)

    def draw(i):
        return md5(f"{m['seed']}:{i}".encode("ascii"), usedforsecurity=False).digest()

    first = {}
    for i in range(1, n + 1):
        note = draw(i)[14]
        first.setdefault("missing" if note < 154 else "null" if note < 167 else "string", i)
        if len(first) == 3:
            break
    points = [first[state] for state in ("missing", "null", "string")]
    long_id = 64 * rng.randint(1, n // 64)
    if long_id not in points:
        points.append(long_id)
    while len(points) < size:
        i = rng.randint(1, n)
        if i not in points:
            points.append(i)
    rng.shuffle(points)

    brands = []
    for i in rng.sample(range(1, n + 1), 256):
        b = draw(i)
        brand = 1 + int.from_bytes(b[1:3], "big") % (16 if b[3] < 51 else 4096)
        if brand >= 100 and brand not in brands:
            brands.append(brand)
        if len(brands) == scans:
            break
    lows = rng.sample(range(5000, 10001, 100), scans)
    ordinary = []
    while len(ordinary) < size:
        i = rng.randint(1, n)
        if i % 64 and i not in ordinary:
            ordinary.append(i)
    large = rng.sample(range(64, n + 1, 64), size)
    categories = ["apparel", "sports", "electronics", "home"]
    terms = [
        ("apparel", 60),
        ("sports", 48),
        ("electronics", 60),
        ("home", 48),
        ("electronics", 48),
    ]
    return {
        "point": [[i] for i in points],
        "selective": [[json.dumps({"brand": b})] for b in brands],
        "broad": [[json.dumps({"category": c})] for c in categories[:scans]],
        "nested": [
            [json.dumps({"category": c, "attrs": {"warranty": {"months": months}}})]
            for c, months in terms[:scans]
        ],
        "range": [[lo, lo + 100] for lo in lows],
        "insert": [[i] for i in range(n + 1, n + size + 1)],
        "update": [[i] for i in ordinary],
        "large_update": [[i] for i in large],
    }


def validate_schedule(ledger, trace, trials, raw, seed):
    blocks = list(schedule.expected(trace, trials, seed))
    require(ledger["blocks"] == blocks, "warmup or timed order mismatch")
    discarded = [
        {"design": d, "workload": t, "probes": list(range(1, len(trace[t]) + 1))}
        for t in w.WRITES
        for d in model.DESIGNS
    ]
    require(ledger["discarded_writes"] == discarded, "discarded warmups mismatch")
    cursor = 0
    for b in blocks:
        task = b["workload"]
        for j, probe in enumerate(b["timed"], 1):
            require(cursor < len(raw), "incomplete observations")
            r = raw[cursor]
            require(
                (
                    r["design"],
                    r["workload"],
                    int(r["trial"]),
                    int(r["position"]),
                    int(r["seq"]),
                    int(r["probe"]),
                )
                == (b["design"], task, b["trial"], b["position"], j, probe),
                "sample identity mismatch",
            )
            require(int(r["ns"]) > 0 and int(r["gap_ns"]) >= 0, "clock")
            cursor += 1
    require(cursor == len(raw), "extra observations")


SETTINGS = {
    "shared_buffers": "49152",
    "work_mem": "65536",
    "maintenance_work_mem": "262144",
    "max_wal_size": "4096",
    "min_wal_size": "80",
    "checkpoint_timeout": "3600",
    "jit": "off",
    "max_parallel_workers_per_gather": "0",
    "max_parallel_maintenance_workers": "0",
    "default_statistics_target": "200",
    "autovacuum": "off",
    "transaction_isolation": "read committed",
    "default_transaction_isolation": "read committed",
    "listen_addresses": "",
    "unix_socket_permissions": "0700",
    "track_io_timing": "on",
    "fsync": "on",
    "synchronous_commit": "on",
    "full_page_writes": "on",
    "wal_level": "replica",
    "plan_cache_mode": "force_custom_plan",
    "TimeZone": "UTC",
    "port": "55438",
    "max_connections": "12",
    "server_version_num": "170012",
    "block_size": "8192",
    "server_encoding": "UTF8",
}


def provenance(folder):
    m = read(folder / "manifest.json")
    seal = m.pop("seal")
    require(seal == evidence.identity(m) and m["phase"] == "complete", "collection seal")
    require(
        UUID(m["run_id"]).version == 4
        and datetime.fromisoformat(m["finished"]) > datetime.fromisoformat(m["started"]),
        "identity",
    )
    sources = evidence.sources()
    require(
        sources == m["sources"] and m["revision"] == evidence.identity(sources),
        "collection sources",
    )
    keys = [
        "protocol",
        "run_id",
        "started",
        "sources",
        "revision",
        "rows",
        "trials",
        "seed",
        "trace_seed",
        "extra",
        "smoke",
        "python",
        "psycopg",
        "packages",
    ]
    require(read(folder / "preflight.json") == {k: m[k] for k in keys}, "preflight")
    require(
        type(m["smoke"]) is bool
        and type(m["seed"]) is int
        and type(m["trace_seed"]) is int
        and m["extra"] == 128,
        "configuration",
    )
    require(
        m["packages"] == {"psycopg": "3.2.9", "psycopg-binary": "3.2.9"}
        and m["psycopg"] == "3.2.9",
        "dependencies",
    )
    require(m["locale"] == ["C", "C"] and "17.12" in m["version"], "database")
    for name in evidence.BASE:
        require(digest(folder / name) == m["artifacts"].get(name), f"artifact mismatch {name}")
    require(SETTINGS.items() <= read(folder / "settings.json").items(), "server settings")
    return m


def nodes(root):
    yield root
    for child in root.get("Plans", []):
        yield from nodes(child)


def plan_predicates(root, d, task, sql, params):
    """Check PG 17.12 verbose custom-plan predicates for these fixed queries.

    Allow filters, index scans and bitmap rechecks, with conjuncts in any
    order. The protocol's literals contain no parentheses or SQL connectives.
    """
    actual = {
        clause
        for node in nodes(root)
        for key in ("Filter", "Index Cond", "Recheck Cond")
        if key in node
        for clause in node[key].replace("(", "").replace(")", "").split(" AND ")
    }
    if task in (*w.WRITES, "point"):
        # Relational inserts and full reads can also have subtype conditions.
        table = "source" if task == "insert" else "products"
        return f"{table}.id = '{params[0]}'::bigint" in actual
    document = d in w.DOCUMENTS
    if task == "range":
        price = "products.doc ->> 'price'::text::integer" if document else "products.price"
        return actual == {f"{price} >= {params[0]}", f"{price} < {params[1]}"}
    facet = json.loads(params[0])
    if "@>" in sql:
        # For these facets jsonb prints attrs before category.
        return actual == {f"products.doc @> '{json.dumps(facet, sort_keys=True)}'::jsonb"}
    if task == "selective":
        brand = "products.brand"
        if document and d != "generated":
            brand = "products.doc ->> 'brand'::text::integer"
        return actual == {f"{brand} = {facet['brand']}"}
    category = "products.doc ->> 'category'::text" if document else "products.category"
    expected = {f"{category} = '{facet['category']}'::text"}
    if task == "nested":
        key = "products.months"
        if document:
            key = "products.doc #>> '{attrs,warranty,months}'::text[]::integer"
        elif d in ("hybrid", "hot"):
            key = "products.attrs #>> '{warranty,months}'::text[]::integer"
        expected.add(f"{key} = {facet['attrs']['warranty']['months']}")
    return actual == expected


def plans(folder, m, queries, controls, trace, checks):
    index = read(folder / "plan-index.json")
    names = set()
    for d, t, p, control, sql in evidence.plan_specs(queries, controls, trace):
        name = evidence.plan_name(d, t, p, control)
        names.add(name)
        fingerprint = digest(folder / name)
        spec = evidence.binding(m["run_id"], d, t, p, control, sql, trace[t][p - 1])
        require(
            index[name] == dict(**spec, sha256=fingerprint) and m["artifacts"][name] == fingerprint,
            f"plan binding {name}",
        )
        (doc,) = read(folder / name)
        root = doc["Plan"]
        require(
            root["Actual Rows"] == 1
            and root["Actual Loops"] == 1
            and "Shared Hit Blocks" in root
            and "WAL Bytes" in root
            and doc["Execution Time"] >= 0,
            name,
        )
        targets = {(a["Schema"], a["Relation Name"]) for a in nodes(root) if "Relation Name" in a}
        expected = {(d, "products")}
        if t == "insert":
            expected.add(("public", "source"))
        if d == "rel" and t in ("insert", "point"):
            expected.update((d, cat) for cat in model.SUBTYPES)
        require(targets == expected, f"plan target {name} {targets}")
        require(plan_predicates(root, d, t, sql, spec["params"]), f"plan predicate {name}")
        if t in w.WRITES:
            require(root["Operation"] == ("Insert" if t == "insert" else "Update"), name)
        elif t != "point":
            require(
                root["Node Type"] == "Aggregate"
                and root["Plans"][0]["Actual Rows"] == checks["reads"][d][t][p - 1],
                f"cardinality {name}",
            )
    require(
        names
        == set(index)
        == {x.relative_to(folder).as_posix() for x in (folder / "plans").rglob("*") if x.is_file()}
        and set(m["artifacts"]) == set(evidence.BASE) | names,
        "artifact inventory",
    )


def index_definition(row):
    """Expected PostgreSQL 17 pg_get_indexdef text including the key expressions."""
    name, d, table = (row[k] for k in ("index", "design", "relation"))
    target = f"INDEX {name} ON {d}.{table} USING"
    if name.endswith("_pkey"):
        return f"CREATE UNIQUE {target} btree (id)"
    if name == "document_idx":
        return f"CREATE {target} gin (doc jsonb_path_ops)"
    category, months, brand, price = "category", "months", "brand", "price"
    if d in ("expr", "generated"):
        category = "((doc ->> 'category'::text))"
        months = "(((doc #>> '{attrs,warranty,months}'::text[]))::integer)"
        price = "(((doc ->> 'price'::text))::integer)"
        if d == "expr":
            brand = "(((doc ->> 'brand'::text))::integer)"
    elif d in ("hybrid", "hot"):
        months = "(((attrs #>> '{warranty,months}'::text[]))::integer)"
    keys = {
        "category_idx": category,
        "price_idx": price,
        "brand_idx": brand,
        "warranty_idx": f"{category}, {months}",
    }
    return f"CREATE {target} btree ({keys[name]})"


def inventories(folder, m, ledger, trace):
    relations = rows(folder / "relations.csv")
    tables = {(d, "products") for d in model.DESIGNS} | {("rel", cat) for cat in model.SUBTYPES}
    require(
        len(relations) == len(tables)
        and {(r["design"], r["relation"]) for r in relations} == tables,
        "relations",
    )
    for r in relations:
        require(
            int(r["total"]) == sum(int(r[k]) for k in ("heap", "toast", "indexes"))
            and int(r["heap"]) > 0
            and int(r["toast"]) >= 0
            and int(r["indexes"]) > 0,
            "relation size",
        )
    idx = rows(folder / "indexes.csv")
    expected = {(d, t, t + "_pkey") for d, t in tables} | {
        (d, "products", sql.split()[2]) for d in model.DESIGNS for sql in model._indexes(d)
    }
    require(
        len(idx) == len(expected)
        and {(r["design"], r["relation"], r["index"]) for r in idx} == expected,
        "indexes",
    )
    for r in idx:
        require(
            int(r["main_bytes"]) > 0 and r["definition"] == index_definition(r),
            "index definition",
        )
    for i, ((d, stmt), r) in enumerate(
        zip(model._steps(m["rows"], m["seed"], 128), rows(folder / "build.csv"), strict=True), 1
    ):
        require(
            (i, d, stmt.split()[0]) == (int(r["step"]), r["design"], r["command"])
            and int(r["ns"]) > 0,
            "build",
        )
    blocks = [b for b in ledger["blocks"] if b["workload"] in w.WRITES]
    for b, r in zip(blocks, rows(folder / "write-cost.csv"), strict=True):
        t = b["workload"]
        require(
            (t, b["design"], b["trial"]) == (r["workload"], r["design"], int(r["trial"])),
            "write order",
        )
        n = len(trace[t])
        require(
            int(r["wal_bytes"]) > 0
            and (int(r["inserted"]), int(r["updated"])) == ((n, 0) if t == "insert" else (0, n))
            and min(int(r["hot_updated"]), int(r["new_page"])) >= 0
            and int(r["hot_updated"]) + int(r["new_page"]) <= int(r["updated"]),
            "write counters",
        )


def validated(folder):
    m = provenance(folder)
    require(m["protocol"] == schedule.VERSION, "protocol version")
    smoke = m["smoke"]
    n, trials = (10000, 2) if smoke else (1000000, schedule.TRIALS)
    require((n, trials) == (m["rows"], m["trials"]), "unexpected run configuration")
    require("17.12" in m["postgres"], "PostgreSQL version mismatch")
    designs = set(model.DESIGNS)
    checks = read(folder / "checks.json")
    require(set(checks["canonical"]) == designs | {"source"}, "missing digests")
    require(set(checks["canonical"].values()) == {m["checksums"]["catalog"]}, "digest mismatch")
    require(
        sum(checks["subtypes"].values()) == n
        and checks["subtypes"] == m["distribution"]["categories"],
        "subtypes",
    )
    require(digest(folder / "traces.json") == m["checksums"]["traces"], "trace digest")
    trace = read(folder / "traces.json")
    tasks = set(w.READS + w.WRITES)
    require(evidence.identity(trace) == evidence.identity(expected_trace(m)), "seeded trace")
    require(set(checks["reads"]) == designs, "missing read checks")
    for d in designs:
        require(checks["reads"][d] == checks["reads"]["rel"], f"read mismatch {d}")
        for task in w.READS:
            counts = checks["reads"][d][task]
            require(len(counts) == len(trace[task]) and min(counts) > 0, "missing counts")
    for task in w.WRITES:
        for i in range(1, trials + 1):
            batch = checks["writes"][f"{task}-{i}"]
            require(set(batch) == designs, "missing write checks")
            for doc in batch.values():
                require(
                    re.fullmatch("[0-9a-f]{64}", doc.get("sha256", ""))
                    and doc["checked"] == len(trace[task])
                    and doc == checks["writes"][f"{task}-1"]["rel"],
                    "write mismatch",
                )
    storage = rows(folder / "storage.csv")
    require(
        len(storage) == len(designs) and {r["design"] for r in storage} == designs,
        "storage coverage",
    )
    for row in storage:
        parts = [r for r in rows(folder / "relations.csv") if r["design"] == row["design"]]
        for k in ("heap", "toast", "indexes", "total"):
            require(int(row[k]) == sum(int(r[k]) for r in parts), "inconsistent storage")
        require(
            int(row["total"]) == sum(int(row[k]) for k in ("heap", "toast", "indexes")),
            "total bytes",
        )
    queries = read(folder / "sql.json")
    controls = {
        d: {task: sql for task in tasks if (sql := w.control_sql(d, task))} for d in designs
    }
    require(read(folder / "controls.json") == controls, "control SQL mismatch")
    require(
        (folder / "setup.sql").read_text() == model.setup_sql(n, m["seed"], 128),
        "setup SQL mismatch",
    )

    require(queries == {d: {t: w.sql(d, t) for t in tasks} for d in designs}, "SQL mismatch")
    proofs = checks["proofs"]
    require(
        set(proofs) == designs | {"source"} and set(proofs["source"]) == set(w.READS),
        "missing proofs",
    )
    for d, entry in proofs.items():
        require(entry == proofs["source"], f"read proof {d}")
        for task, hashes in entry.items():
            require(
                len(hashes) == len(trace[task])
                and all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes),
                "proof size",
            )
    plans(folder, m, queries, controls, trace, checks)
    ledger = read(folder / "order.json")
    raw = rows(folder / "samples.csv")
    require(digest(folder / "order.json") == m["checksums"]["order"], "order digest")
    validate_schedule(ledger, trace, trials, raw, m["trace_seed"])
    require(
        [(b["trial"], b["workload"]) for b in ledger["blocks"] if b["position"] == 1]
        == [(b["trial"], b["workload"]) for b in m["blocks"]],
        "phase log",
    )
    inventories(folder, m, ledger, trace)
    result = list(evidence.summary(raw))
    require(
        rows(folder / "summary.csv") == [{k: str(v) for k, v in row.items()} for row in result],
        "summary",
    )
    startup.validate(folder, m, trace)
    studies.validate(folder, m)
    extras.validate(folder, m)
    service.validate(folder, m)
    return {(r["design"], r["workload"]): r for r in result}


def validate(folder):
    return {k: r["median_us"] for k, r in validated(folder).items()}


def distinct(paths):
    data = [read(p / "manifest.json") for p in paths]
    for key in ("run_id", "started"):
        require(len({m[key] for m in data}) == len(paths), f"duplicate {key}")
    # validate_schedule already fixes the order. Ignore formatting and inter-call
    # gaps so reserializing an identical sequence of latencies cannot count twice.
    streams = {tuple(int(r["ns"]) for r in rows(p / "samples.csv")) for p in paths}
    require(len(streams) == len(paths), "duplicate stream")
    for k in [
        "revision",
        "rows",
        "trials",
        "cpu",
        "memory",
        "logical_cpu",
        "platform",
        "python",
        "packages",
        "postgres",
        "version",
        "locale",
    ]:
        require(all(m[k] == data[0][k] for m in data), "different " + k)
    return data


def variation(first, second, third):
    compare(first, second)
    validate(third)
    a, _, c = distinct((first, second, third))
    require(
        a["trace_seed"] != c["trace_seed"]
        and a["seed"] != c["seed"]
        and a["checksums"]["catalog"] != c["checksums"]["catalog"]
        and a["checksums"]["traces"] != c["checksums"]["traces"],
        "expected seed variation",
    )


def compare(first, second, output=None):
    a, b = validate(first), validate(second)
    x, y = distinct((first, second))
    require((x["seed"], x["trace_seed"]) == (y["seed"], y["trace_seed"]), "different seeds")
    for f in ("setup.sql", "sql.json", "traces.json", "checks.json", "controls.json", "order.json"):
        require(digest(first / f) == digest(second / f), f"replication differs in {f}")
    changes = [(d, t, a[d, t], b[d, t], 100 * (b[d, t] / a[d, t] - 1)) for d, t in sorted(a)]
    print(f"Median absolute change {median(abs(r[-1]) for r in changes):.2f}%")
    print("Largest absolute change", max(changes, key=lambda r: abs(r[-1])))
    if output:
        require(
            output.suffix == ".csv"
            and not output.is_symlink()
            and all(not output.resolve().is_relative_to(p.resolve()) for p in (first, second))
            and (not output.exists() or output.stat().st_nlink == 1),
            "unsafe CSV output",
        )
        with output.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["design", "workload", "first_us", "repeat_us", "change_pct"])
            writer.writerows(changes)
    return changes


def maintenance(folder):
    """Check that the two phases describe one continuing database per arm."""
    m = sustain.validate(folder)
    for result in m["arms"]:
        last = result["warm"]["after"]
        first = result["measured"]["before"]
        for key in ("updates", "hot", "new_page", "vacuum_count", "analyze_count"):
            require(first[key] == last[key], "maintenance reset")
        for key in ("wal", "autovacuum_count", "autoanalyze_count"):
            require(first[key] >= last[key], "maintenance counter discontinuity")
        for phase in ("warm", "measured"):
            window = result[phase]
            require(window["before"]["wal"] > 0 and window["wal_bytes"] > 0, "maintenance WAL")
            if window["summary"]["elapsed_ns"] >= 1_000_000_000:
                require(window["samples"], "missing maintenance observations")
            for snap in [window["before"], *window["samples"], window["after"]]:
                require(
                    0 <= snap["hot"] + snap["new_page"] <= snap["updates"], "maintenance update mix"
                )
                require(snap["autovacuum_count"] <= snap["updates"], "maintenance cycles")
    return m


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("first", type=Path)
    cli.add_argument("second", type=Path, nargs="?")
    cli.add_argument("--csv", type=Path)
    cli.add_argument(
        "--maintenance",
        action="store_true",
        help="Verify the separate background maintenance experiment",
    )
    args = cli.parse_args()
    if args.maintenance:
        print("Verified", maintenance(args.first)["run_id"])
    elif args.second:
        compare(args.first, args.second, args.csv)
    else:
        print(len(validate(args.first)), "cells verified")
