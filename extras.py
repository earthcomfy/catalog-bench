"""One-pass write diagnostics on a disposable clone, separate from the trial series."""

import hashlib
import json
import random
import re
from time import perf_counter_ns

import model
import workloads as w

FILE = "extras.json"
LENGTHS = {"short": 96, "long": 5120}


def _schedule(traces, seed, smoke):
    """Match IDs and positions within each study. Shuffle the arm order separately."""
    rng = random.Random(seed)
    rows = 1024 if smoke else 8192
    stock = [p[0] for p in traces["update"]]
    insert = [p[0] for p in traces["insert"]]
    rng.shuffle(stock)
    rng.shuffle(insert)
    subset = rng.sample([i for i in range(1, rows + 1) if i % 64], len(stock))
    data = {"order": [], "subset_rows": rows}
    for study, designs, variants, ids in (
        ("stock", model.DESIGNS, [""], stock),
        ("length", ("plain", "gin"), LENGTHS, insert),
        ("fillfactor", ("hybrid", "hot"), ("80", "100"), subset),
        ("brand", ("expr", "generated"), [""], subset),
    ):
        arms = {}
        for d in designs:
            for variant in variants:
                name = f"{d}_{variant}" if variant else d
                schema = d if study == "stock" else f"diag_{name}"
                if study == "stock":
                    sql = w.stock_sql(d)
                elif study == "length":
                    sql = (
                        f"INSERT INTO {schema}.products SELECT id,doc FROM stage_{variant} "
                        "WHERE id=%s::bigint RETURNING id"
                    )
                else:
                    sql = w.sql(d, "update").replace(f"{d}.products", f"{schema}.products")
                arms[name] = {
                    "design": d,
                    "schema": schema,
                    "variant": variant,
                    "ids": ids.copy(),
                    "sql": sql,
                }
        names = list(arms)
        rng.shuffle(names)
        data["order"].extend([[study, name] for name in names])
        data[study] = arms
    return data


def _description(i, variant):
    # Both lengths use prefixes of the same low-compressibility ASCII string.
    return hashlib.shake_256(str(i).encode()).hexdigest(LENGTHS[variant] // 2)


def _stage(c, ids):
    for variant in LENGTHS:
        c.execute(f"CREATE TEMP TABLE stage_{variant} (id bigint PRIMARY KEY,doc jsonb NOT NULL)")
        for i in ids:
            c.execute(
                f"INSERT INTO stage_{variant} SELECT id,"
                "jsonb_set(doc,'{attrs,description}',to_jsonb(%s::text),false) "
                "FROM public.source WHERE id=%s",
                (_description(i, variant), i),
            )


def _setup(c, study, arm, n):
    d, schema, variant = arm["design"], arm["schema"], arm["variant"]
    if study == "stock":
        return
    c.execute(f"CREATE SCHEMA {schema}")
    table = f"{schema}.products"
    if study == "brand":
        c.execute(
            f"CREATE TABLE {table} (LIKE {d}.products INCLUDING ALL EXCLUDING INDEXES, "
            "PRIMARY KEY (id))"
        )
        key = "brand" if d == "generated" else "((doc->>'brand')::integer)"
        c.execute(f"CREATE INDEX brand_idx ON {table} ({key})")
    else:
        fill = int(variant) if study == "fillfactor" else 100
        c.execute(
            f"CREATE TABLE {table} (LIKE {d}.products INCLUDING ALL) WITH (fillfactor={fill})"
        )
    c.execute(model._canonical(d).replace(f"{d}.", f"{schema}."))
    if study == "length":
        return
    sql = model._root_select(d, f"public.source WHERE id <= {n} ORDER BY id")
    if c.execute(sql.replace(f"{d}.products", table)).rowcount != n:
        raise ValueError("Incomplete diagnostic subset")
    c.execute(f"VACUUM (ANALYZE) {table}")
    arm["total_bytes"] = c.execute(f"SELECT pg_total_relation_size('{table}')").fetchone()[0]
    if study == "brand":
        arm["index_bytes"] = c.execute(f"SELECT pg_relation_size('{schema}.brand_idx')").fetchone()[
            0
        ]


def _snapshot(c, schema):
    c.execute("SELECT pg_stat_force_next_flush()")
    c.execute("SELECT pg_stat_clear_snapshot()")
    return c.execute(
        """SELECT pg_current_wal_insert_lsn()-'0/0'::pg_lsn,
        n_tup_ins,n_tup_upd,n_tup_hot_upd,n_tup_newpage_upd
        FROM pg_stat_user_tables WHERE schemaname=%s AND relname='products'""",
        (schema,),
    ).fetchone()


def _cycle(c, sql, params, expected):
    samples = []
    for value, target in zip(params, expected, strict=True):
        start = perf_counter_ns()
        rows = c.execute(sql, (value,), prepare=False).fetchall()
        samples.append(perf_counter_ns() - start)
        if rows != [target]:
            raise ValueError(f"Diagnostic result mismatch for {sql}, {value}")
    return samples


def _brand(c, arm, original, n):
    table = arm["schema"] + ".products"
    key = "brand" if arm["design"] == "generated" else "(doc->>'brand')::integer"
    point = f"SELECT id,doc::text FROM {table} WHERE id=%s::bigint"
    count = f"SELECT count(*) FROM {table} WHERE {key}=%s::integer"
    ids = arm["ids"]
    brands = [json.loads(original[i])["brand"] for i in ids]
    members = {}
    for sql in (
        f"SELECT (doc->>'brand')::integer,id FROM public.source WHERE id <= {n} ORDER BY id",
        f"SELECT {key},id FROM {table} ORDER BY id",
    ):
        groups = {}
        for brand, i in c.execute(sql).fetchall():
            groups.setdefault(brand, []).append(i)
        if members and members != groups:
            raise ValueError("Diagnostic brand memberships differ")
        members = groups
    matches = [len(members[b]) for b in brands]
    arm.update(brands=brands, matches=matches)
    for name, sql, params, targets in (
        ("point_ns", point, ids, [(i, original[i]) for i in ids]),
        ("count_ns", count, brands, [(m,) for m in matches]),
    ):
        _cycle(c, sql, params, targets)
        arm[name] = _cycle(c, sql, params, targets)


def _documents(c, table, ids):
    rows = c.execute(
        f"SELECT id,doc::text FROM {table} WHERE id=ANY(%s::bigint[]) ORDER BY id", (ids,)
    ).fetchall()
    if [i for i, _ in rows] != sorted(ids):
        raise ValueError(f"Missing diagnostic rows in {table}")
    return dict(rows)


def _check(study, variant, original, observed):
    digest = hashlib.sha256()
    for i, text in original.items():
        doc = json.loads(text)
        if study == "length":
            doc["attrs"]["description"] = _description(i, variant)
        elif study == "stock":
            doc["stock"] += 1
        else:
            doc["attrs"]["reviews"] += 1
        if json.dumps(doc, sort_keys=True) != json.dumps(json.loads(observed[i]), sort_keys=True):
            raise ValueError(f"Diagnostic document mismatch for {study} at {i}")
        digest.update(f"{i}\t{observed[i]}\n".encode())
    return digest.hexdigest()


COUNTERS = ("wal_bytes", "inserted", "updated", "hot_updated", "new_page")


def collect(c, out, traces, trace_seed, smoke):
    data = _schedule(traces, trace_seed, smoke)
    _stage(c, data["length"]["plain_short"]["ids"])
    for study, name in data["order"]:
        arm = data[study][name]
        ids, schema = arm["ids"], arm["schema"]
        _setup(c, study, arm, data["subset_rows"])
        original = _documents(c, "public.source", ids)
        target = f"{schema}.canonical"
        if study == "brand":
            _brand(c, arm, original, data["subset_rows"])
        elif study == "length":
            _documents(c, "stage_" + arm["variant"], ids)
        elif _documents(c, target, ids) != original:
            raise ValueError("Diagnostic baseline mismatch")
        expected = [(i,) for i in ids]
        before = _snapshot(c, schema)
        start = perf_counter_ns()
        arm["ns"] = _cycle(c, arm["sql"], ids, expected)
        arm["elapsed_ns"] = perf_counter_ns() - start
        after = _snapshot(c, schema)
        for key, x, y in zip(COUNTERS, before, after, strict=True):
            arm[key] = int(y - x)
        arm["sha256"] = _check(study, arm["variant"], original, _documents(c, target, ids))
    _validate(data, traces, trace_seed, smoke)
    (out / FILE).write_text(json.dumps(data, sort_keys=True, allow_nan=False) + "\n")
    return data


def _positive(values, n):
    return (
        isinstance(values, list)
        and len(values) == n
        and all(type(v) is int and v > 0 for v in values)
    )


def _validate(data, traces, seed, smoke):
    spec = _schedule(traces, seed, smoke)
    count = 10 if smoke else 100
    if (
        set(data) != set(spec)
        or data["order"] != spec["order"]
        or data["subset_rows"] != spec["subset_rows"]
    ):
        raise ValueError("Diagnostic schedule mismatch")
    refs = {}
    for study, name in spec["order"]:
        if set(data[study]) != set(spec[study]):
            raise ValueError("Unexpected diagnostic arms")
        arm = data[study][name]
        expected = spec[study][name]
        if any(arm.get(k) != v for k, v in expected.items()) or not _positive(arm["ids"], count):
            raise ValueError("Diagnostic trace or SQL mismatch")
        if (
            not _positive(arm["ns"], count)
            or type(arm["elapsed_ns"]) is not int
            or arm["elapsed_ns"] < sum(arm["ns"])
            or any(type(arm[k]) is not int or arm[k] < 0 for k in COUNTERS)
            or not arm["wal_bytes"]
            or arm["inserted"] != (count if study == "length" else 0)
            or arm["updated"] != count - arm["inserted"]
            or arm["hot_updated"] + arm["new_page"] > arm["updated"]
        ):
            raise ValueError("Invalid diagnostic timing or counters")
        key = (
            ("length", arm["variant"])
            if study == "length"
            else ("stock" if study == "stock" else "reviews")
        )
        digest = arm["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", digest) or refs.setdefault(key, digest) != digest:
            raise ValueError("Diagnostic document proofs disagree")
        if study in ("fillfactor", "brand") and not _positive([arm["total_bytes"]], 1):
            raise ValueError("Missing diagnostic table size")
        if study == "brand" and (
            not all(_positive(arm[k], count) for k in ("brands", "matches", "point_ns", "count_ns"))
            or max(arm["brands"]) > 4096
            or max(arm["matches"]) > data["subset_rows"]
            or not _positive([arm["index_bytes"]], 1)
            or arm["index_bytes"] >= arm["total_bytes"]
            or any(refs.setdefault(k, arm[k]) != arm[k] for k in ("brands", "matches"))
        ):
            raise ValueError("Invalid single-index brand evidence")
    if refs["length", "short"] == refs["length", "long"]:
        raise ValueError("Length arms returned identical documents")


def validate(folder, meta):
    data = json.loads((folder / FILE).read_text())
    traces = json.loads((folder / "traces.json").read_text())
    _validate(data, traces, meta["trace_seed"], meta["smoke"])
    return data
