"""Names and query semantics shared by the report and figures."""

DESIGNS = {
    "rel": ("Relational", "Four joins to rebuild the product"),
    "plain": ("Plain JSONB", "Stored document · primary key only"),
    "gin": ("JSONB + GIN", "Whole-document GIN index"),
    "expr": ("JSONB + B-trees", "Four expression indexes"),
    "hybrid": ("Hybrid", "Typed columns + JSONB attributes"),
}

WORKLOADS = {
    "point": (
        "Full product by ID",
        "Plain JSONB returns a stored document. The relational query uses four subtype joins to rebuild the same response.",
    ),
    "selective": (
        "Brand count",
        "Plain JSONB and GIN use the same containment query. The targeted B-tree tests the extracted brand ID.",
    ),
    "broad": (
        "Category count",
        "Each category has equal weight. A common category can require many heap visits even with an index.",
    ),
    "nested": (
        "Category + warranty",
        "The count requires both a category and a warranty term. The expression indexes use scalar comparisons while GIN uses containment.",
    ),
    "range": (
        "Price range",
        "Each query counts prices in a 100-cent interval. The targeted B-tree orders prices as integers. A document GIN index cannot supply that ordering.",
    ),
    "insert": (
        "Insert",
        "Each insert reads a product already staged as JSONB. Timings include splitting fields and maintaining indexes. Short bursts exclude later maintenance.",
    ),
    "update": (
        "Update",
        "Increment one review count on an ordinary product. Hybrid stores the count in JSONB alongside other attributes. Relational updates a typed column.",
    ),
    "large_update": (
        "Large update",
        "Increment one review count on a product with a long description. The review count and description share a single value in the JSONB designs and hybrid.",
    ),
}

ICONS = {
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
