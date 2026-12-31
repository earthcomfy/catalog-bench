"""Small, ordered sensitivity experiments on a disposable baseline clone."""

import hashlib
import json
import random
import re
from time import perf_counter_ns

import model
import workloads as w

FILE = "controls-study.json"
EXPRESSION = "(doc->>'brand')::integer"
EXTRA_INDEX = f"CREATE INDEX control_brand ON generated.products (({EXPRESSION}))"
EXPLAIN = "EXPLAIN (ANALYZE, VERBOSE, BUFFERS, TIMING OFF, FORMAT JSON) "
STATES = ("clean", "dirty", "vacuumed")


def _median_x2(ns):
    values = sorted(ns)
    return values[(len(ns) - 1) // 2] + values[len(ns) // 2]


def _digest(rows):
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def _page(d):
    fields = w.projection_sql(d).split(" FROM ", 1)[0]
    predicate = w.sql(d, "selective").removeprefix("SELECT count(*) ")
    return f"{fields} {predicate} ORDER BY id LIMIT 20"


def _schedule(traces, seed, smoke):
    """Shuffle arms inside each phase. Schema and visibility changes impose phase order."""
    rng = random.Random(seed)
    cycles = 1 if smoke else 3
    points = [list(p) for p in traces["point"]]
    rare = list(traces["selective"][0])
    brand = json.loads(rare[0])["brand"]

    def block(study, d, variant, sql, probes):
        return {
            "study": study,
            "design": d,
            "variant": variant,
            "sql": sql,
            "probes": probes,
            "warm": 1,
            "cycles": cycles,
        }

    baseline = []
    for d in (*model.DESIGNS, "directed"):
        sql = (
            w.sql("rel", "point").replace("rel.canonical", "rel.directed")
            if d == "directed"
            else w.sql(d, "point")
        )
        for mode in ("generic", "unprepared"):
            baseline.append(block("point", d, mode, sql, points))
        if d == "directed":
            continue
        baseline.append(block("projection", d, "unprepared", w.projection_sql(d), points))
        baseline.append(block("page", d, "rare", _page(d), [rare]))
        for label, probe in (
            ("popular", ['{"brand": 1}']),
            ("rare", rare),
            ("absent", ['{"brand": 4097}']),
        ):
            baseline.append(block("brand", d, label, w.sql(d, "selective"), [probe]))
            if d in ("plain", "gin", "expr"):
                baseline.append(block("operator", d, label, w.control_sql(d, "selective"), [probe]))
        for label, months in (("common", 12), ("rare", 60)):
            probe = json.dumps({"category": "apparel", "attrs": {"warranty": {"months": months}}})
            baseline.append(block("warranty", d, label, w.sql(d, "nested"), [[probe]]))
            if d in ("plain", "gin", "expr"):
                baseline.append(
                    block("warranty_alt", d, label, w.control_sql(d, "nested"), [[probe]])
                )
        for width in (100, 2500):
            baseline.append(
                block("price", d, str(width), w.sql(d, "range"), [[5000, 5000 + width]])
            )
        if d in ("plain", "gin", "expr"):
            for cat in ("sports", "apparel"):
                param = [[json.dumps({"category": cat})]]
                baseline.append(block("category", d, cat, w.sql(d, "broad"), param))
                baseline.append(block("category_alt", d, cat, w.control_sql(d, "broad"), param))
    rng.shuffle(baseline)
    yield "baseline", baseline
    for phase in ("before", "after"):
        arms = [
            block("connector", d, phase, w.attribute_sql(d), [["USB-C"]]) for d in model.DESIGNS
        ]
        rng.shuffle(arms)
        yield phase, arms
    for state in STATES:
        arms = []
        for label, key in (("column", "brand"), ("expression", EXPRESSION)):
            sql = f"SELECT count(*) FROM generated.products WHERE {key} = %s::integer"
            for mode in ("on", "off"):
                arms.append(
                    block("coverage", "generated", f"{state}:{label}:{mode}", sql, [[brand]])
                )
        rng.shuffle(arms)
        yield state, arms


def _reference_key(b):
    study = b["study"]
    if study in ("brand", "operator", "coverage"):
        return "brand", "rare" if study == "coverage" else b["variant"]
    study = study.removesuffix("_alt")
    return study, b["variant"] if study in ("warranty", "category", "price") else ""


def _members(conn, sql, params):
    if not sql.startswith("SELECT count(*) "):
        raise ValueError(f"Unknown control count: {sql}")
    return conn.execute(
        sql.replace("SELECT count(*) ", "SELECT id ", 1) + " ORDER BY id", params
    ).fetchall()


def _reference(conn, b, rare):
    study, _ = _reference_key(b)
    params = b["probes"][0]
    if study in ("projection", "point"):
        sql = w.projection_sql("source") if study == "projection" else w.sql("source", "point")
        return [conn.execute(sql, p).fetchall() for p in b["probes"]]
    if study == "page":
        return [conn.execute(_page("source"), params).fetchall()]
    if study == "connector":
        sql = """SELECT count(*) FROM reference_catalog WHERE doc->>'category' = 'electronics'
                 AND doc#>>'{attrs,connector}' = %s::text"""
    elif study in ("category", "price"):
        sql = w.sql("source", "broad" if study == "category" else "range")
    elif study == "brand":
        sql = w.sql("source", "selective")
        if b["study"] == "coverage":
            params = rare
    else:
        sql = w.sql("source", "nested")
    return _members(conn, sql, params)


def _measure(conn, b, reference):
    """Check all warm and timed responses. Replay probe one once for plan diagnostics."""
    sql, probes = b["sql"], b["probes"]
    generic = b["variant"] == "generic"
    mode = "force_generic_plan" if generic else "force_custom_plan"
    conn.execute(f"SET plan_cache_mode = {mode}")
    if b["study"] == "coverage":
        conn.execute("SET enable_indexonlyscan = " + b["variant"].split(":")[-1])
    if b["study"] in ("projection", "point", "page"):
        expected = reference
        matches = sum(map(len, expected))
    else:
        if _members(conn, sql, probes[0]) != reference:
            raise ValueError(f"Control membership mismatch: {sql}")
        matches = len(reference)
        expected = [[(matches,)]]
    ns = []
    for cycle in range(b["warm"] + b["cycles"]):
        for params, target in zip(probes, expected, strict=True):
            start = perf_counter_ns()
            rows = conn.execute(sql, params, prepare=generic).fetchall()
            elapsed = perf_counter_ns() - start
            if rows != target:
                raise ValueError(f"Control mismatch: {sql} {params}")
            if cycle >= b["warm"]:
                ns.append(elapsed)

    if generic:
        # Psycopg can prepare separate statements for different integer parameter widths.
        prepared = conn.execute(
            """SELECT name, generic_plans, custom_plans FROM
                pg_prepared_statements WHERE statement = %s ORDER BY prepare_time""",
            (sql.replace("%s", "$1"),),
        ).fetchall()
        b["generic_plans"] = sum(row[1] for row in prepared)
        b["custom_plans"] = sum(row[2] for row in prepared)
        if not prepared or not re.fullmatch(r"_pg3_\d+", prepared[0][0]):
            raise ValueError("Missing prepared point statement")
        replay = f'EXECUTE "{prepared[0][0]}" ({int(probes[0][0])})'
        plan = conn.execute(EXPLAIN + replay).fetchone()[0][0]
    else:
        plan = conn.execute(EXPLAIN + sql, probes[0]).fetchone()[0][0]
    b.update(
        ns=ns, median_x2_ns=_median_x2(ns), matches=matches, sha256=_digest(reference), plan=plan
    )


def _indexes():
    return [(d, sql) for d in model.DESIGNS if (sql := w.attribute_index(d))] + [
        ("generated", EXTRA_INDEX)
    ]


def _build(conn, d, sql):
    name = f"{d}.{sql.split()[2]}"
    start = perf_counter_ns()
    conn.execute(sql)
    elapsed = perf_counter_ns() - start
    size = conn.execute("SELECT pg_relation_size(%s::regclass)", (name,)).fetchone()[0]
    table = "rel.electronics" if d == "rel" else f"{d}.products"
    conn.execute("ANALYZE " + table)
    return {"design": d, "sql": sql, "build_ns": elapsed, "main_bytes": size}


def _visibility(conn, extension):
    pages = conn.execute("""SELECT pg_relation_size('generated.products')
                             / current_setting('block_size')::integer""").fetchone()[0]
    visible = None
    if extension:
        visible = conn.execute("""SELECT all_visible FROM
                                pg_visibility_map_summary('generated.products')""").fetchone()[0]
    return {"pages": pages, "all_visible": visible}


def collect(conn, out, traces, seed, smoke):
    n = min(p[0] for p in traces["insert"]) - 1
    conn.execute(
        f"CREATE OR REPLACE TEMP VIEW reference_catalog AS SELECT id, doc "
        f"FROM public.source WHERE id <= {n}"
    )
    extension = conn.execute("""SELECT EXISTS (SELECT FROM pg_available_extensions
                                WHERE name='pg_visibility')""").fetchone()[0]
    if extension:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_visibility")
    data = {"seed": seed, "blocks": [], "indexes": [], "visibility": {}, "pg_visibility": extension}
    refs = {}
    # None disables explicit preparation too. Only prepare=True calls should be prepared.
    old_threshold = conn.prepare_threshold
    conn.prepare_threshold = 1_000_000
    try:
        for phase, blocks in _schedule(traces, seed, smoke):
            if phase == "after":
                data["indexes"].extend(_build(conn, d, sql) for d, sql in _indexes()[:-1])
            elif phase == "clean":
                data["indexes"].append(_build(conn, "generated", EXTRA_INDEX))
            elif phase == "dirty":
                # Rewrite one in 100 rows, preserving the logical catalog.
                data["rewritten"] = conn.execute(
                    "UPDATE generated.products SET doc = doc WHERE id % 100 = 0"
                ).rowcount
            elif phase == "vacuumed":
                conn.execute("VACUUM (ANALYZE) generated.products")
            if phase in STATES:
                data["visibility"][phase] = _visibility(conn, extension)
            for b in blocks:
                key = _reference_key(b)
                if key not in refs:
                    refs[key] = _reference(conn, b, traces["selective"][0])
                _measure(conn, b, refs[key])
                data["blocks"].append(b)
    finally:
        conn.prepare_threshold = old_threshold
        conn.execute("RESET plan_cache_mode")
        conn.execute("RESET enable_indexonlyscan")
    _validate(data, traces, seed, smoke, n)
    (out / FILE).write_text(json.dumps(data, sort_keys=True, allow_nan=False) + "\n")


def _positive(value):
    return type(value) is int and value > 0


def _nodes(plan):
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _validate_block(b, spec, refs, n):
    if any(b[key] != value for key, value in spec.items()):
        raise ValueError("Control order or query mismatch")
    count = len(spec["probes"]) * spec["cycles"]
    ns = b["ns"]
    if (
        len(ns) != count
        or not all(map(_positive, ns))
        or not _positive(b["median_x2_ns"])
        or _median_x2(ns) != b["median_x2_ns"]
    ):
        raise ValueError("Bad control times")
    if b["variant"] == "generic" and (
        b["generic_plans"] != count + len(spec["probes"]) or b["custom_plans"] != 0
    ):
        raise ValueError("Expected generic plan reuse")
    k = _reference_key(b)
    matches = b["matches"]
    if (
        type(matches) is not int
        or not 0 <= matches <= n
        or not re.fullmatch("[0-9a-f]{64}", b["sha256"])
    ):
        raise ValueError("Invalid control response")
    if (matches == 0) != (k == ("brand", "absent")) or (not matches and b["sha256"] != _digest([])):
        raise ValueError("Unexpected empty control")
    if k[0] in ("point", "projection") and matches != len(spec["probes"]):
        raise ValueError("Point trace incomplete")
    evidence = matches, b["sha256"]
    if refs.setdefault(k, evidence) != evidence:
        raise ValueError("Control results differ")
    root = b["plan"]["Plan"]
    schema = "rel" if b["design"] == "directed" else b["design"]
    table = "electronics" if schema == "rel" and k[0] == "connector" else "products"
    if (
        root["Actual Rows"] != (matches if k[0] == "page" else 1)
        or root["Actual Loops"] != 1
        or "Shared Hit Blocks" not in root
        or "Shared Read Blocks" not in root
        or not any(
            p.get("Schema") == schema and p.get("Relation Name") == table for p in _nodes(root)
        )
    ):
        raise ValueError("Invalid control plan")
    if k[0] not in ("point", "projection", "page") and (
        root["Node Type"] != "Aggregate" or root["Plans"][0]["Actual Rows"] != matches
    ):
        raise ValueError("Invalid count plan")


def _validate(data, traces, seed, smoke, n):
    if data["seed"] != seed or data["rewritten"] != n // 100:
        raise ValueError("Control seed or churn mismatch")
    for item, (d, sql) in zip(data["indexes"], _indexes(), strict=True):
        if (
            item["design"] != d
            or item["sql"] != sql
            or not _positive(item["build_ns"])
            or not _positive(item["main_bytes"])
        ):
            raise ValueError("Invalid control index")
    for state in STATES:
        pages = data["visibility"][state]
        visible = pages["all_visible"]
        if (
            not _positive(pages["pages"])
            or type(data["pg_visibility"]) is not bool
            or (visible is not None) != data["pg_visibility"]
            or (
                visible is not None
                and (type(visible) is not int or not 0 <= visible <= pages["pages"])
            )
        ):
            raise ValueError("Invalid visibility evidence")
    refs = {}
    specs = (b for _, blocks in _schedule(traces, seed, smoke) for b in blocks)
    for b, spec in zip(data["blocks"], specs, strict=True):
        _validate_block(b, spec, refs, n)
    if refs["page", ""][0] != min(20, refs["brand", "rare"][0]):
        raise ValueError("Incomplete ordered page")


def validate(folder, meta):
    data = json.loads((folder / FILE).read_text())
    traces = json.loads((folder / "traces.json").read_text())
    _validate(data, traces, meta["trace_seed"], meta["smoke"], meta["rows"])
