import hashlib
import json
import unittest
from unittest.mock import Mock, patch

import model
import workloads as w


class WorkloadTests(unittest.TestCase):
    def trace(self, smoke=True, seed=123):
        conn = Mock()
        conn.execute.return_value.fetchone.side_effect = [
            (i,) for i in (1, 2, 3, 5, 99, 100, 100, 101, 102, 103, 104)
        ]
        return w.traces(conn, 10000 if smoke else 1000000, seed, smoke)

    def test_trace_is_replayable(self):
        for smoke, size, scans, n in [(True, 10, 2, 10000), (False, 100, 5, 1000000)]:
            t = self.trace(smoke)
            self.assertEqual(t, self.trace(smoke))
            self.assertNotEqual(t["point"], self.trace(smoke, seed=124)["point"])
            self.assertEqual(
                [json.loads(p)["brand"] for (p,) in t["selective"]],
                list(range(100, 100 + scans)),
            )
            self.assertEqual(set(t), set(w.READS + w.WRITES))
            self.assertEqual({i for (i,) in t["insert"]}, set(range(n + 1, n + 1 + size)))
            self.assertTrue(all(i % 64 for (i,) in t["update"]))
            self.assertTrue(all(i % 64 == 0 for (i,) in t["large_update"]))
            self.assertTrue({(1,), (2,), (3,)} <= set(t["point"]))
            for name, calls in t.items():
                self.assertEqual(
                    len(calls),
                    size
                    if name in (*w.WRITES, "point")
                    else min(scans, 4)
                    if name == "broad"
                    else scans,
                )
                json.dumps(calls)
                if name in w.FACETS:
                    self.assertTrue(all(isinstance(json.loads(q), dict) for (q,) in calls))
                    self.assertIn("@>", w.sql("gin", name))
                    self.assertIn("@>", w.sql("plain", name))
                    self.assertNotIn("@>", w.sql("expr", name))
                if name in (*w.WRITES, "point"):
                    self.assertEqual(len(set(calls)), size)
                for design in model.DESIGNS:
                    self.assertEqual(w.sql(design, name).count("%s"), len(calls[0]))
                    control = w.control_sql(design, name)
                    self.assertEqual(
                        control is not None, design in ("plain", "gin", "expr") and name in w.FACETS
                    )
                    if control:
                        self.assertEqual(control.count("%s"), len(calls[0]))
                        self.assertNotEqual("@>" in control, "@>" in w.sql(design, name))

    def test_exact_read_proofs_include_source_in_probe_order(self):
        params = {name: [] for name in w.READS}
        params["point"] = [(7,), (4,)]
        params["selective"] = [('{"brand":100}',)]
        docs = ['{"note": "é"}', '{"note": null}']
        members = "{3,4}"
        conn = Mock()
        cursor = conn.execute.return_value
        cursor.fetchall.side_effect = [[(7, docs[0])]] * 3 + [[(4, docs[1])]] * 3 + [[(2,)]] * 3
        cursor.fetchone.return_value = (members,)
        proofs = {}
        designs = ("generated", "hot")
        counts = w.verify_reads(conn, designs, params, proofs)
        self.assertEqual(counts, {d: {"point": [1, 1], "selective": [2]} for d in designs})
        self.assertEqual(set(proofs), {"source", *designs})
        for proof in proofs.values():
            self.assertEqual(proof["point"], [hashlib.sha256(s.encode()).hexdigest() for s in docs])
            self.assertEqual(proof["selective"], [hashlib.sha256(members.encode()).hexdigest()])
        membership = [c.args[0] for c in conn.execute.call_args_list if "array_agg" in c.args[0]]
        self.assertEqual(len(membership), 3)
        self.assertTrue(all("array_agg(id ORDER BY id)::text" in query for query in membership))

    def test_membership_difference_fails_even_with_identical_counts(self):
        params = {name: [] for name in w.READS}
        params["broad"] = [('{"category":"sports"}',)]
        with (
            patch.object(w, "_result", side_effect=[(2, "{3,4}"), (2, "{3,5}")]),
            self.assertRaises(AssertionError),
        ):
            w.verify_reads(None, ["plain"], params)

    def test_post_write_oracle(self):
        source = [(1, '{"attrs":{"reviews":3,"note":null}}')]
        for observed, valid in [
            ([(1, '{"attrs":{"reviews":4,"note":null}}')], True),
            ([(1, '{"attrs":{"reviews":4}}')], False),  # dropped explicit null
            (source, False),  # no-op
            ([], False),  # dropped row
        ]:
            conn = Mock()
            conn.execute.return_value.fetchall.side_effect = [source, observed]
            if valid:
                self.assertEqual(w.verify_writes(conn, "plain", "update", [(1,)])["checked"], 1)
            else:
                with self.assertRaises(AssertionError):
                    w.verify_writes(conn, "plain", "update", [(1,)])

    def test_write_oracle_rejects_type_changes_at_any_depth(self):
        for replacement in (True, 1.0, "1"):
            conn = Mock()
            source = {"attrs": {"reviews": 0, "note": None}, "stock": 1}
            actual = {"stock": replacement, "attrs": {"note": None, "reviews": 1}}
            conn.execute.return_value.fetchall.side_effect = [
                [(1, json.dumps(doc))] for doc in (source, actual)
            ]
            with self.assertRaisesRegex(AssertionError, "document mismatch"):
                w.verify_writes(conn, "hot", "update", [(1,)])
        conn = Mock()
        conn.execute.return_value.fetchall.side_effect = [
            [(64, '{"attrs":{"reviews":0}}')],
            [(64, '{"attrs":{"reviews":true}}')],
        ]
        with self.assertRaisesRegex(AssertionError, "document mismatch"):
            w.verify_writes(conn, "flat", "large_update", [(64,)])


if __name__ == "__main__":
    unittest.main()
