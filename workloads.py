"""Build queries and shared parameter traces, then check results against the source."""

import hashlib
import json
import random

import model

READS = ("point", "selective", "broad", "nested", "range")
WRITES = ("insert", "update", "large_update")
DOCUMENTS = ("plain", "gin", "expr", "generated")
FACETS = ("selective", "broad", "nested")


def _table(design):
    if design == "source":
        return "reference_catalog"
    if design not in model.DESIGNS:
        raise ValueError(design)
    return f"{design}.products"


def _filter(design, workload, flip=False):
    """Return FROM ... WHERE ... for both COUNT(*) and exact membership tests."""
    table = _table(design)
    if design in DOCUMENTS or design == "source":
        brand = "brand" if design == "generated" else "(doc->>'brand')::integer"
        category = "(doc->>'category')"
        price = "(doc->>'price')::integer"
        months = "(doc#>>'{attrs,warranty,months}')::integer"
    else:
        brand, category, price = "brand", "category", "price"
        months = "months" if design in ("rel", "flat") else "(attrs#>>'{warranty,months}')::integer"

    containment = (design in ("plain", "gin")) != flip
    if workload in FACETS and containment:
        condition = "doc @> %s::jsonb"
    elif workload == "selective":
        condition = f"{brand} = (%s::jsonb->>'brand')::integer"
    elif workload == "nested":
        table += " CROSS JOIN (VALUES (%s::jsonb)) AS params(facet)"
        condition = (
            f"{category} = facet->>'category' AND "
            f"{months} = (facet#>>'{{attrs,warranty,months}}')::integer"
        )
    elif workload == "broad":
        condition = f"{category} = (%s::jsonb->>'category')"
    elif workload == "range":
        condition = f"{price} >= %s::integer AND {price} < %s::integer"
    else:
        raise ValueError(workload)
    return f"FROM {table} WHERE {condition}"


def sql(design, workload):
    if design not in model.DESIGNS and design != "source":
        raise ValueError(design)
    if workload == "point":
        table = "reference_catalog" if design == "source" else f"{design}.canonical"
        return f"SELECT id, doc::text FROM {table} WHERE id = %s::bigint"
    if workload in READS:
        return "SELECT count(*) " + _filter(design, workload)
    if workload not in WRITES or design == "source":
        raise ValueError((design, workload))
    if workload == "insert":
        return model.insert_sql(design)

    if design in ("rel", "flat", "hot"):
        assignment = "reviews = reviews + 1"
    else:
        column, path = ("attrs", "{reviews}") if design == "hybrid" else ("doc", "{attrs,reviews}")
        assignment = (
            f"{column} = jsonb_set({column}, '{path}', "
            f"to_jsonb(({column}#>>'{path}')::integer + 1), false)"
        )
    return f"UPDATE {design}.products SET {assignment} WHERE id = %s::bigint RETURNING id"


def control_sql(design, workload):
    """Switch between containment and scalar predicates for untimed plans."""
    if design in ("plain", "gin", "expr") and workload in FACETS:
        return "SELECT count(*) " + _filter(design, workload, flip=True)
    return None


def projection_sql(d):
    """Fetch only the listing fields for a single ID."""
    fields = "id, title, price"
    if d in DOCUMENTS or d == "source":
        fields = "id, doc->>'title' AS title, (doc->>'price')::integer AS price"
    return f"SELECT {fields} FROM {_table(d)} WHERE id = %s::bigint"


def _connector(d):
    """Use the same connector expression and electronics restriction for query and index."""
    if d == "rel":
        return "rel.electronics", "connector", ""
    if d in ("expr", "generated", "source"):
        return _table(d), "(doc#>>'{attrs,connector}')", "(doc->>'category') = 'electronics'"
    key = "connector" if d == "flat" else "(attrs->>'connector')"
    return _table(d), key, "category = 'electronics'"


def attribute_sql(d):
    """Count electronics with a particular connector."""
    if d in ("plain", "gin"):
        return (
            f"SELECT count(*) FROM {_table(d)} WHERE doc @> "
            "jsonb_build_object('category', 'electronics', "
            "'attrs', jsonb_build_object('connector', %s::text))"
        )
    table, key, predicate = _connector(d)
    condition = f"{predicate} AND " if predicate else ""
    return f"SELECT count(*) FROM {table} WHERE {condition}{key} = %s::text"


def attribute_index(d):
    """One additional index for the connector query, unless already covered by GIN."""
    if d not in model.DESIGNS:
        raise ValueError(d)
    if d == "gin":
        return None
    if d == "plain":
        return "CREATE INDEX connector_idx ON plain.products USING gin (doc jsonb_path_ops)"
    table, key, predicate = _connector(d)
    where = f" WHERE {predicate}" if predicate else ""
    return f"CREATE INDEX connector_idx ON {table} ({key}){where}"


def stock_sql(d):
    """Increment stock, a typed field in both hybrid designs."""
    if d not in model.DESIGNS:
        raise ValueError(d)
    assignment = "stock = stock + 1"
    if d in DOCUMENTS:
        assignment = (
            "doc = jsonb_set(doc, '{stock}', to_jsonb((doc->>'stock')::integer + 1), false)"
        )
    return f"UPDATE {d}.products SET {assignment} WHERE id = %s::bigint RETURNING id"


def traces(conn, n, seed, smoke):
    """The seed selects probes independently of the seed used to build the catalog."""
    if n < 10000:
        raise ValueError("use at least 10000 rows")
    conn.execute(
        f"CREATE OR REPLACE TEMP VIEW reference_catalog AS "
        f"SELECT id,doc FROM source WHERE id <= {int(n)}"
    )
    rng = random.Random(seed)
    size, scans = (10, 2) if smoke else (100, 5)
    points = []
    # Include every note state even in the smaller smoke trace.
    for predicate in (
        "doc#>'{attrs,note}' IS NULL",
        "doc#>'{attrs,note}' = 'null'::jsonb",
        "jsonb_typeof(doc#>'{attrs,note}') = 'string'",
    ):
        row = conn.execute(
            f"SELECT id FROM reference_catalog WHERE {predicate} ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            raise AssertionError(f"catalog lacks {predicate}")
        points.append(row[0])
    points.extend(i for i in [rng.randrange(1, n // 64 + 1) * 64] if i not in points)
    while len(points) < size:
        i = rng.randint(1, n)
        if i not in points:
            points.append(i)
    rng.shuffle(points)

    # Sampling products weights brands by their frequency in the catalog.
    brands = []
    for i in rng.sample(range(1, n + 1), 256):
        brand = conn.execute(
            "SELECT (doc->>'brand')::integer FROM reference_catalog WHERE id=%s", (i,)
        ).fetchone()[0]
        if brand >= 100 and brand not in brands:
            brands.append(brand)
        if len(brands) == scans:
            break
    if len(brands) != scans:
        raise AssertionError("insufficient distinct non-head brands")

    categories = ["apparel", "sports", "electronics", "home"]
    nested = [
        ("apparel", 60),
        ("sports", 48),
        ("electronics", 60),
        ("home", 48),
        ("electronics", 48),
    ]
    lows = rng.sample(range(5000, 10001, 100), scans)
    normal = []
    while len(normal) < size:
        i = rng.randint(1, n)
        if i % 64 and i not in normal:
            normal.append(i)
    large = rng.sample(range(64, n + 1, 64), size)
    return {
        "point": [(i,) for i in points],
        "selective": [(json.dumps({"brand": b}),) for b in brands],
        "broad": [(json.dumps({"category": c}),) for c in categories[:scans]],
        "nested": [
            (json.dumps({"category": c, "attrs": {"warranty": {"months": m}}}),)
            for c, m in nested[:scans]
        ],
        "range": [(lo, lo + 100) for lo in lows],
        "insert": [(n + i + 1,) for i in range(size)],
        "update": [(i,) for i in normal],
        "large_update": [(i,) for i in large],
    }


def _result(conn, design, workload, params):
    rows = conn.execute(sql(design, workload), params).fetchall()
    if workload == "point":
        if len(rows) != 1 or rows[0][0] != params[0]:
            raise AssertionError((design, workload, params, len(rows)))
        return 1, rows[0][1]
    # Equal counts can hide different sets of matching IDs.
    members = conn.execute(
        "SELECT array_agg(id ORDER BY id)::text " + _filter(design, workload), params
    ).fetchone()[0]
    count = rows[0][0]
    if not count:
        raise AssertionError(f"empty {design} {workload} for {params}")
    return count, members


def verify_reads(conn, designs, traces, proofs=None):
    """Compare exact results and optionally retain SHA-256 of each returned text value."""
    result = {d: {} for d in designs}
    if proofs is not None:
        proofs.update({d: {task: [] for task in READS} for d in ("source", *result)})

    def checked_result(design, workload, params):
        count, text = _result(conn, design, workload, params)
        if proofs is not None:
            proofs[design][workload].append(hashlib.sha256(text.encode("utf-8")).hexdigest())
        return count, text

    for workload in READS:
        for params in traces[workload]:
            expected = checked_result("source", workload, params)
            for design in result:
                actual = checked_result(design, workload, params)
                if actual != expected:
                    raise AssertionError(f"{design} {workload} mismatch for {params}")
                result[design].setdefault(workload, []).append(actual[0])
    return result


def verify_writes(conn, design, workload, params):
    """Check all touched IDs and every field against independently transformed source."""
    if design not in model.DESIGNS or workload not in WRITES:
        raise ValueError((design, workload))
    ids = sorted(i for (i,) in params)
    if len(ids) != len(set(ids)) or not ids:
        raise AssertionError(f"invalid {workload} trace")
    select = "SELECT id,doc::text FROM {} WHERE id = ANY(%s::bigint[]) ORDER BY id"
    expected = conn.execute(select.format("source"), (ids,)).fetchall()
    actual = conn.execute(select.format(f"{design}.canonical"), (ids,)).fetchall()
    if [i for i, _ in expected] != ids or [i for i, _ in actual] != ids:
        raise AssertionError(f"{design} {workload}: missing or duplicate key")
    digest = hashlib.sha256()
    for (i, original), (_, observed) in zip(expected, actual, strict=True):
        target = json.loads(original)
        if workload != "insert":
            if (i % 64 == 0) != (workload == "large_update"):
                raise AssertionError(f"wrong size cohort for {i}")
            target["attrs"]["reviews"] += 1
        # Object key order is irrelevant, but Python equality equates true, 1 and 1.0.
        if json.dumps(json.loads(observed), sort_keys=True) != json.dumps(target, sort_keys=True):
            raise AssertionError(f"{design} {workload}: document mismatch at {i}")
        digest.update(f"{i}\t{observed}\n".encode())
    return {"checked": len(ids), "sha256": digest.hexdigest()}
