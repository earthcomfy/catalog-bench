import json
import unittest
from unittest.mock import Mock, patch

import model
import workloads as w


class WorkloadTests(unittest.TestCase):
    def trace(self, smoke=True):
        conn = Mock()
        conn.execute.return_value.fetchone.side_effect = [(1,), (2,), (3,)] + [
            (i,) for i in range(100, 105)
        ]
        return w.traces(conn, 10000 if smoke else 1000000, 123, smoke)

    def test_trace_is_replayable(self):
        for smoke, size, scans, n in [(True, 10, 2, 10000), (False, 100, 5, 1000000)]:
            t = self.trace(smoke)
            self.assertEqual(t, self.trace(smoke))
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
                    if control:
                        self.assertEqual(control.count("%s"), len(calls[0]))
                        self.assertNotEqual("@>" in control, "@>" in w.sql(design, name))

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


if __name__ == "__main__":
    unittest.main()
