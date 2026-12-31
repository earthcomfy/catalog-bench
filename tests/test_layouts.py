import unittest

import model
import workloads as w


class LayoutTests(unittest.TestCase):
    def test_setup_includes_each_layout_and_one_alternate_view(self):
        names = ("rel", "plain", "gin", "expr", "hybrid", "flat", "generated", "hot")
        self.assertEqual(model.DESIGNS, names)
        setup = model.setup_sql(10000, 123, 128)
        for d in names:
            self.assertEqual(setup.count(f"CREATE VIEW {d}.canonical "), 1)
            self.assertEqual(setup.count(f"INSERT INTO {d}.products "), 1)
        self.assertEqual(setup.count(".directed AS"), 1)
        self.assertEqual(model._canonical("rel").count("LEFT JOIN"), len(model.SUBTYPES))
        directed = model._canonical("rel", directed=True)
        self.assertIn(directed, setup)
        self.assertNotIn("JOIN", directed)
        for cat in model.SUBTYPES:
            self.assertIn(f"WHEN '{cat}' THEN (SELECT", directed)
            self.assertIn(f"FROM rel.{cat} WHERE {cat}.id = products.id)", directed)

    def test_flat_category_requires_own_fields_and_excludes_all_others(self):
        ddl = "\n".join(model._ddl("flat"))
        self.assertNotIn("jsonb", ddl)
        self.assertNotIn("JOIN", model._canonical("flat"))
        for cat, spec in model.SUBTYPES.items():
            for field, kind, _ in spec:
                self.assertIn(
                    f"{field} {kind} CHECK ((category = '{cat}') = ({field} IS NOT NULL))", ddl
                )
                self.assertIn(f"doc#>>'{{attrs,{field}}}'", model.insert_sql("flat"))
                self.assertIn(f"'{field}', products.{field}", model._canonical("flat"))

    def test_generated_and_expression_use_same_non_brand_indexes(self):
        ddl = "\n".join(model._ddl("generated"))
        self.assertIn("brand integer GENERATED ALWAYS AS ((doc->>'brand')::integer) STORED", ddl)
        self.assertIn("generated.products (id, doc) SELECT id, doc", model.insert_sql("generated"))
        indexes = [s.replace("generated.", "expr.") for s in model._indexes("generated")]
        self.assertTrue(indexes[0].endswith("(brand)"))
        self.assertEqual(indexes[1:], list(model._indexes("expr"))[1:])
        self.assertIn("WHERE brand =", w.sql("generated", "selective"))
        for task in ("nested", "broad", "range", "point", "update", "large_update"):
            self.assertEqual(
                w.sql("generated", task).replace("generated.", "expr."), w.sql("expr", task)
            )

    def test_hot_has_single_typed_reviews_counter(self):
        self.assertIn("NOT jsonb_exists(attrs, 'reviews')", "\n".join(model._ddl("hot")))
        self.assertIn("(doc->'attrs')-'reviews'", model.insert_sql("hot"))
        self.assertIn("attrs || jsonb_build_object('reviews',reviews)", model._canonical("hot"))
        self.assertEqual(
            [s.replace("hot.", "hybrid.") for s in model._indexes("hot")],
            list(model._indexes("hybrid")),
        )
        for d in model.DESIGNS:
            self.assertEqual(
                "reviews = reviews + 1" in w.sql(d, "update"), d in ("rel", "flat", "hot")
            )

    def test_control_queries_and_incremental_index(self):
        for d in model.DESIGNS:
            for stmt in (w.projection_sql(d), w.attribute_sql(d), w.stock_sql(d)):
                self.assertEqual(stmt.count("%s"), 1)
            self.assertIn(f"FROM {d}.products WHERE id = %s::bigint", w.projection_sql(d))
            self.assertIn("%s::text", w.attribute_sql(d))
            self.assertEqual("@>" in w.attribute_sql(d), d in ("plain", "gin"))
            self.assertEqual("jsonb_set" in w.stock_sql(d), d in w.DOCUMENTS)
            self.assertTrue(w.stock_sql(d).endswith("RETURNING id"))
            index = w.attribute_index(d)
            if d == "gin":
                self.assertIsNone(index)
            elif d == "plain":
                self.assertIn("USING gin (doc jsonb_path_ops)", index)
            else:
                self.assertIn("connector", index.split(" ON ")[1])
                self.assertIn("electronics", index)
