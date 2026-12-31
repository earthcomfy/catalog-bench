"""Generate the catalog, schemas and SQL for all eight layouts."""

DESIGNS = ("rel", "plain", "gin", "expr", "hybrid", "flat", "generated", "hot")
# category -> (field name, type, expression over deterministic draws)
SUBTYPES = {
    "apparel": (
        ("size", "text", "(ARRAY['XS','S','M','L','XL','XXL'])[1+x%6]"),
        ("fabric", "text", "(ARRAY['cotton','polyester','wool','linen'])[1+y%4]"),
    ),
    "electronics": (
        ("watts", "integer", "(ARRAY[5,10,20,45,65,90,120,240])[1+x%8]"),
        ("connector", "text", "(ARRAY['USB-C','USB-A','barrel'])[1+y%3]"),
    ),
    "home": (
        ("width_mm", "integer", "150+5*(x%201)"),
        ("finish", "text", "(ARRAY['oak','matte','gloss','stone','walnut'])[1+y%5]"),
    ),
    "sports": (
        ("weight_g", "integer", "50+10*x"),
        ("activity", "text", "(ARRAY['cycling','running','climbing','hiking'])[1+y%4]"),
    ),
}


def _source(n, seed):
    draws = ", ".join(f"get_byte(h,{i}) AS b{i}" for i in range(16))
    variants = []
    for cat, spec in SUBTYPES.items():
        fields = ", ".join(f"'{k}', {v}" for k, _, v in spec)
        variants.append(f"WHEN '{cat}' THEN jsonb_build_object({fields})")
    cases = "\n        ".join(variants)
    return f"""INSERT INTO public.source
WITH hashes AS MATERIALIZED (
    SELECT id, decode(md5('{seed}:' || id::text), 'hex') AS h
    FROM generate_series(1::bigint, {n}::bigint) AS g(id)
), draws AS (
    SELECT id, {draws} FROM hashes
), catalog AS (
    SELECT *,
        CASE WHEN b0<108 THEN 'apparel' WHEN b0<180 THEN 'electronics'
             WHEN b0<231 THEN 'home' ELSE 'sports' END AS category,
        1+(256*b1+b2) % CASE WHEN b3<51 THEN 16 ELSE 4096 END AS brand,
        (256*b4+b5) AS cents, b6 AS x, b7 AS y,
        CASE WHEN b8<26 THEN 0 WHEN b8<51 THEN 3 WHEN b8<103 THEN 6
             WHEN b8<192 THEN 12 WHEN b8<230 THEN 24 WHEN b8<243 THEN 36
             WHEN b8<251 THEN 48 ELSE 60 END AS months
    FROM draws
)
SELECT id, jsonb_build_object(
    'category', category, 'brand', brand,
    'title', (ARRAY['Classic','Studio','Everyday','Pro','Light','Essential'])[1+b9%6]
        || ' ' || CASE category WHEN 'apparel' THEN 'shirt' WHEN 'electronics' THEN 'adapter'
             WHEN 'home' THEN 'shelf' ELSE 'pack' END || ' ' || id::text,
    'price', 500+(cents * CASE category WHEN 'apparel' THEN 15000 WHEN 'electronics'
             THEN 99000 WHEN 'home' THEN 50000 ELSE 29000 END::bigint / 65536)::integer,
    'stock', CASE WHEN b10<26 THEN 0 ELSE 1+(256*b11+b12)%499 END,
    'attrs', jsonb_build_object(
        'reviews', (b13*b13)/16, 'warranty', jsonb_build_object('months',months),
        'description', CASE WHEN id%64=0 THEN
            (SELECT string_agg(md5('{seed}:' || id || ':' || part), '' ORDER BY part)
             FROM generate_series(1,128+b15%65) AS p(part))
        ELSE repeat('Product details and care. ',1+b15%5) END)
    || CASE category
        {cases}
       END
    || CASE WHEN b14<154 THEN '{{}}'::jsonb WHEN b14<167 THEN '{{"note":null}}'::jsonb
            ELSE jsonb_build_object('note', (ARRAY['clearance','new','online only'])[1+b14%3]) END
) FROM catalog ORDER BY id"""


def _object_check(root, fields):
    """Strict JSON type and integer domain checks, including presence."""
    tests = []
    for field in fields:
        path = f"{root}.{field}"
        if field in ("title", "category", "description"):
            tests.append(f'{path}.type() == "string"')
        else:
            tests.extend(
                [
                    f'{path}.type() == "number"',
                    f"{path} >= 0",
                    f"{path} <= 2147483647",
                    f"{path}.floor() == {path}",
                ]
            )
    return " &&\n    ".join(tests)


_CATEGORIES = "('apparel','electronics','home','sports')"
_KEYS = f"""id bigint PRIMARY KEY CHECK (id > 0),
    category text NOT NULL CHECK (category IN {_CATEGORIES}),
    brand integer NOT NULL CHECK (brand >= 0),
    title text NOT NULL,
    price integer NOT NULL CHECK (price >= 0),
    stock integer NOT NULL CHECK (stock >= 0)"""
_ATTRS = ("reviews", "description", "warranty.months")
_COLUMNS = """id, doc->>'category', (doc->>'brand')::integer, doc->>'title',
    (doc->>'price')::integer, (doc->>'stock')::integer"""


def _ddl(d):
    yield f"CREATE SCHEMA {d}"
    if d in ("rel", "flat"):
        columns = (
            _KEYS
            + """,
    months integer NOT NULL CHECK (months >= 0),
    reviews integer NOT NULL CHECK (reviews >= 0),
    note text, note_present boolean NOT NULL CHECK (note_present OR note IS NULL),
    description text NOT NULL"""
        )
        if d == "flat":
            # Each field is required in its own category and forbidden in every other.
            for cat, spec in SUBTYPES.items():
                for name, kind, _ in spec:
                    columns += (
                        f",\n    {name} {kind} CHECK ((category = '{cat}') = ({name} IS NOT NULL))"
                    )
    elif d in ("hybrid", "hot"):
        fields = _ATTRS if d == "hybrid" else tuple(k for k in _ATTRS if k != "reviews")
        columns = (
            _KEYS
            + f""",
    attrs jsonb NOT NULL CHECK ((attrs @@ 'strict {_object_check("$", fields)}') IS TRUE),
    CHECK (jsonb_typeof(attrs->'note') IN ('null','string'))"""
        )
        if d == "hot":
            columns += """,
    reviews integer NOT NULL CHECK (reviews >= 0),
    CHECK (NOT jsonb_exists(attrs, 'reviews'))"""
    else:
        core = _object_check("$", ("category", "brand", "title", "price", "stock"))
        columns = f"""id bigint PRIMARY KEY CHECK (id > 0),
    doc jsonb NOT NULL CHECK ((doc @@ 'strict {core} &&
    {_object_check("$.attrs", _ATTRS)}') IS TRUE),
    CHECK (doc->>'category' IN {_CATEGORIES}),
    CHECK (jsonb_typeof(doc#>'{{attrs,note}}') IN ('null','string'))"""
        if d == "generated":
            columns += """,
    brand integer GENERATED ALWAYS AS ((doc->>'brand')::integer) STORED"""
    yield f"CREATE TABLE {d}.products (\n    {columns}\n)"
    if d == "rel":
        for cat, spec in SUBTYPES.items():
            fields = ", ".join(f"{k} {t} NOT NULL" for k, t, _ in spec)
            yield f"CREATE TABLE rel.{cat} (id bigint PRIMARY KEY, {fields})"


def _root_select(d, source):
    target = f"{d}.products"
    if d in ("rel", "flat"):
        # Preserve the distinction between an absent note and an explicit JSON null.
        cols = (
            _COLUMNS
            + """,
    (doc#>>'{attrs,warranty,months}')::integer, (doc#>>'{attrs,reviews}')::integer,
    doc#>>'{attrs,note}', jsonb_exists(doc->'attrs','note'), doc#>>'{attrs,description}'"""
        )
        if d == "flat":
            for cat in SUBTYPES:
                cols += ",\n    " + _sub_columns(cat)
    elif d == "hybrid":
        cols = _COLUMNS + ", doc->'attrs'"
    elif d == "hot":
        cols = _COLUMNS + ", (doc->'attrs')-'reviews', (doc#>>'{attrs,reviews}')::integer"
    else:
        if d == "generated":
            target += " (id, doc)"
        cols = "id, doc"
    return f"INSERT INTO {target} SELECT {cols} FROM {source}"


def _sub_columns(cat):
    return ", ".join(f"(doc#>>'{{attrs,{k}}}')::{t}" for k, t, _ in SUBTYPES[cat])


def _sub_select(cat, source):
    return f"""INSERT INTO rel.{cat} SELECT id, {_sub_columns(cat)} FROM {source}
    WHERE doc->>'category' = '{cat}'"""


def insert_sql(design):
    """Insert one staged product, including any relational subtype."""
    source = "public.source WHERE id=%s::bigint"
    if design != "rel":
        return _root_select(design, source) + " RETURNING id"
    ctes = [f"payload AS MATERIALIZED (SELECT * FROM {source})"]
    ctes.extend(f"add_{cat} AS ({_sub_select(cat, 'payload')})" for cat in SUBTYPES)
    return "WITH " + ",\n".join(ctes) + "\n" + _root_select(design, "payload") + " RETURNING id"


def _canonical(d, directed=False):
    view = "directed" if directed else "canonical"
    base = f"CREATE VIEW {d}.{view} AS SELECT id, "
    if d not in ("rel", "flat", "hybrid", "hot"):
        return base + f"doc FROM {d}.products"
    attrs = "attrs || jsonb_build_object('reviews',reviews)" if d == "hot" else "attrs"
    joins = ""
    if d in ("rel", "flat"):
        variants = []
        for cat, spec in SUBTYPES.items():
            owner = cat if d == "rel" else "products"
            fields = ", ".join(f"'{k}', {owner}.{k}" for k, _, _ in spec)
            value = f"jsonb_build_object({fields})"
            if directed:
                value = f"(SELECT {value} FROM rel.{cat} WHERE {cat}.id = products.id)"
            elif d == "rel":
                joins += f"\nLEFT JOIN rel.{cat} USING (id)"
            variants.append(f"WHEN '{cat}' THEN {value}")
        attrs = (
            """jsonb_build_object('warranty',jsonb_build_object('months',months),
             'reviews',reviews,'description',description)
    || CASE WHEN note_present THEN jsonb_build_object('note',note) ELSE '{}'::jsonb END
    || CASE category
        """
            + "\n        ".join(variants)
            + "\n       END"
        )
    return (
        base
        + f"""jsonb_build_object(
    'category', category, 'brand', brand, 'title', title, 'price', price, 'stock', stock,
    'attrs', {attrs}) AS doc FROM {d}.products{joins}"""
    )


def _indexes(d):
    if d == "gin":
        yield "CREATE INDEX document_idx ON gin.products USING gin (doc jsonb_path_ops)"
    if d in ("rel", "expr", "hybrid", "flat", "generated", "hot"):
        brand, price, category, months = "brand", "price", "category", "months"
        if d in ("expr", "generated"):
            if d == "expr":
                brand = "((doc->>'brand')::integer)"
            price = "((doc->>'price')::integer)"
            category = "(doc->>'category')"
            months = "((doc#>>'{attrs,warranty,months}')::integer)"
        elif d in ("hybrid", "hot"):
            months = "((attrs#>>'{warranty,months}')::integer)"
        for name, keys in [
            ("brand", brand),
            ("price", price),
            ("category", category),
            ("warranty", category + ", " + months),
        ]:
            yield f"CREATE INDEX {name}_idx ON {d}.products ({keys})"


def _steps(n, seed, extra):
    assert all(type(v) is int for v in (n, seed, extra)) and n > 0 and extra >= 0
    yield "source", "CREATE TABLE public.source (id bigint PRIMARY KEY, doc jsonb NOT NULL)"
    yield "source", _source(n + extra, seed)
    yield "source", "VACUUM (ANALYZE) public.source"
    for d in DESIGNS:
        for stmt in _ddl(d):
            yield d, stmt
        yield d, _root_select(d, f"public.source WHERE id <= {n} ORDER BY id")
        if d == "rel":
            for cat in SUBTYPES:
                yield d, _sub_select(cat, "public.source") + f" AND id <= {n} ORDER BY id"
                yield d, f"ALTER TABLE rel.{cat} ADD FOREIGN KEY (id) REFERENCES rel.products"
                yield d, f"VACUUM (ANALYZE) rel.{cat}"
        yield d, _canonical(d)
        if d == "rel":
            yield d, _canonical(d, directed=True)
        for stmt in _indexes(d):
            yield d, stmt
        yield d, f"VACUUM (ANALYZE) {d}.products"


def setup_sql(n, seed, extra):
    return ";\n\n".join(stmt for _, stmt in _steps(n, seed, extra)) + ";\n"


def build(conn, n, seed, extra):
    previous = None
    for stage, stmt in _steps(n, seed, extra):
        if stage != previous:
            print(f"Loading {stage} …", flush=True)
            previous = stage
        conn.execute(stmt)
