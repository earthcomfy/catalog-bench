"""Names and query semantics shared by the report and figures."""

DESIGNS = {
    "rel": ("Relational · subtypes", "Rebuilds the product with four subtype joins"),
    "plain": ("Plain JSONB", "Stored document · primary key only"),
    "gin": ("JSONB + GIN", "Whole-document GIN index"),
    "expr": ("JSONB + expressions", "Four B-tree indexes on JSONB expressions"),
    "hybrid": ("Hybrid · JSONB reviews", "Typed fields · review count in JSONB attributes"),
    "flat": ("Relational · 1 row", "One typed row per product · no joins"),
    "generated": ("JSONB + typed brand", "Indexed generated integer brand + 3 expression indexes"),
    "hot": ("Hybrid · typed reviews", "JSONB attributes · review count in an integer column"),
}

WORKLOADS = {
    "point": (
        "Full product by ID",
        "Each lookup returns the same product as text. The four document layouts return stored JSONB. The others build it on demand, using four subtype joins in one relational layout and one row in the other.",
    ),
    "selective": (
        "Brand count",
        "Each query counts one low-frequency brand (ID ≥ 100). Plain JSONB and GIN use containment. The two other document layouts compare an extracted integer or a stored generated column.",
    ),
    "broad": (
        "Category count",
        "Each category in the trace gets equal weight even though category sizes differ. Common categories can require many heap visits even with an index.",
    ),
    "nested": (
        "Category + warranty",
        "The count requires both a category and a warranty term. Plain JSONB and GIN use containment. The other layouts compare two scalar values.",
    ),
    "range": (
        "Price range",
        "Each query counts prices in a 100-cent interval. A B-tree can order prices as integers. A document GIN index cannot supply that ordering.",
    ),
    "insert": (
        "Insert",
        "Each insert reads a product already staged as JSONB. Timings include splitting fields and maintaining indexes. Short bursts exclude later maintenance.",
    ),
    "update": (
        "Update",
        "Increment one review count on an ordinary product. Both relational layouts and the hybrid with a typed count update an integer column. The others modify JSONB.",
    ),
    "large_update": (
        "Large update",
        "Increment one review count on a product with a long description. The four document layouts and the hybrid with a JSONB count store the count and description together in one JSONB value.",
    ),
}

ICONS = {
    "flat": "M4 6h16q1 0 1 1v10q0 1-1 1H4q-1 0-1-1V7q0-1 1-1 M9 6v12M15 6v12",
    "generated": "M9 3H7q-2 0-2 2v4q0 3-3 3 3 0 3 3v4q0 2 2 2h2 M11 5h10v14H11zM11 10h10M11 14.5h10",
    "hot": "M12 4H4a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h8M3 9h8M8 9v11 M15 7l-2 10M20 7l-2 10M12 10h10M11 14h10",
    "db": "M3 5.5a9 3.5 0 1 0 18 0a9 3.5 0 1 0 -18 0 M3 5.5v13c0 4.7 18 4.7 18 0v-13 M3 12c0 4.7 18 4.7 18 0",
    "down": "M6 9l6 6 6-6",
    "download": "M12 3v12m-5-5 5 5 5-5 M4 15v4a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 0 0 20 19v-4",
    "ext": "M5 19 19 5M6 5h13v13",
    "plain": "M9 3H7q-2 0-2 2v4q0 3-3 3 3 0 3 3v4q0 2 2 2h2 M15 3h2q2 0 2 2v4q0 3 3 3-3 0-3 3v4q0 2-2 2h-2",
    "gin": "M3 3h18v5H3zM6 8v11h3M6 13h3M12 12h9M12 18.5h9",
    "expr": "M8 3h8v5H8zM12 8v4M5 16v-4h14v4M2 16h6v5H2zM16 16h6v5h-6z",
    "hybrid": "M11 4H4a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h7M3 9h8M8 9v11 M15 4h1q2 0 2 2v3q0 3 3 3-3 0-3 3v3q0 2-2 2h-1",
    "rel": "M4 3.5h16q1 0 1 1v15q0 1-1 1H4q-1 0-1-1v-15q0-1 1-1 M3 9h18M3 15h18M10 9v11",
    "code": "M7 6l-6 6 6 6M17 6l6 6-6 6M14 3l-4 18",
    "timer": "M4 14a8 8 0 1 0 16 0 8 8 0 1 0-16 0 M9 2h6M12 6V2M12 14l3-4M18 8l2-2",
    "book": "M12 6Q8 3 2 4v15q6-1 10 2 4-3 10-2V4q-6-1-10 2v15",
    "up": "M12 20V4m-6 6 6-6 6 6",
    "dn": "M12 4v16m-6-6 6 6 6-6",
}
