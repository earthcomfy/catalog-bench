"""Offline checks for the matched first-pass update diagnostic."""

import tempfile
import unittest
from pathlib import Path

import evidence
import review_updates as study


def fixture(spec):
    page = {
        "checked": study.N,
        "pages": [0] * study.COUNT,
        "heap_bytes": 8192 * 128,
        "toast_bytes": 8192,
        "index_bytes": 8192 * 10,
        "total_bytes": 8192 * 140,
    }
    row = dict(
        spec,
        ns=list(range(1, study.COUNT + 1)),
        elapsed_ns=45000,
        start=[100, 4096, 0, 0, 0, 0, 0],
        end=[500, 4096, 256, 2, 1, 0, 0],
        before=page,
        after=dict(page, pages=[1] + [0] * 255),
    )
    row.update(study.metrics(row))
    return row


class ReviewTests(unittest.TestCase):
    def test_schedule_and_ddl(self):
        ids, order = study.schedule()
        self.assertEqual(len(set(ids)), 256)
        self.assertTrue(all(1 <= i <= 4096 for i in ids))
        self.assertEqual(len(order), 32)
        variants = set()
        for first, last in zip(order[:16], reversed(order[16:]), strict=True):
            self.assertEqual((first["trial"], last["trial"]), (1, 2))
            self.assertEqual(first["position"] + last["position"], 17)
            self.assertEqual(list(study.setup(first)), list(study.setup(last)))
            sql = "\n".join(study.setup(first))
            variants.add(sql)
            self.assertEqual("INDEX warranty_idx " in sql, first["warranty"])
            self.assertEqual(sql.count("CREATE INDEX "), 3 + first["warranty"])
            self.assertIn(f"WITH (fillfactor={first['fillfactor']})", sql)
            self.assertIn(f"FROM stage_{first['length']} ORDER BY id", sql)
            self.assertTrue(sql.endswith(f"VACUUM (ANALYZE) {first['design']}.products"))
        self.assertEqual(len(variants), 16)

    def test_metrics_and_corruption(self):
        spec = study.schedule()[1][0]
        row = fixture(spec)
        self.assertEqual((row["median_us"], row["p95_us"], row["wal_bytes"]), (0.1285, 0.244, 400))
        study.check(row, spec, 8192)
        for key, bad in (
            ("ns", [True] * 256),
            ("wal_bytes", 401),
            ("p95_us", 1),
            ("elapsed_ns", 100),
            ("position", 2),
            ("toast_inserted", -1),
            ("after", row["before"]),
            ("end", [500, 4096, 256, 256, 1, 0, 0]),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                changed = dict(row, **{key: bad})
                if key == "end":
                    changed.update(study.metrics(changed))
                study.check(changed, spec, 8192)

    def test_run_validation(self):
        pre = dict(
            study.protocol(),
            run_id="d34df0e9-da0f-46a9-9eb3-5b58bb1bc08b",
            started="2026-01-01T00:00:00+00:00",
        )
        data = {
            "run_id": pre["run_id"],
            "started": pre["started"],
            "ended": "2026-01-01T00:00:01+00:00",
            "ids": pre["ids"],
            "arms": [fixture(spec) for spec in pre["order"]],
            "preflight": evidence.identity(pre),
            "settings": study.SETTINGS,
        }
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            study.write(folder / "preflight.json", pre)

            def seal():
                data.pop("seal", None)
                data["seal"] = evidence.identity(data)
                study.write(folder / study.FILE, data)

            seal()
            self.assertEqual(study.validate(folder), data)
            data["arms"][0]["median_us"] = 42
            seal()
            with self.assertRaises(ValueError):
                study.validate(folder)
            data["arms"][0] = fixture(pre["order"][0])
            pre["sources"]["review_updates.py"] = "a" * 64
            study.write(folder / "preflight.json", pre)
            data["preflight"] = evidence.identity(pre)
            seal()
            with self.assertRaises(ValueError):
                study.validate(folder)
