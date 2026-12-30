import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import model
import report
import verify


class SchemaTests(unittest.TestCase):
    def test_schema_parity(self):
        for d in ("rel", "expr", "hybrid"):
            indexes = list(model._indexes(d))
            self.assertEqual(len(indexes), 4)
            self.assertEqual(
                {sql.split()[2] for sql in indexes},
                {"price_idx", "brand_idx", "category_idx", "warranty_idx"},
            )
        self.assertEqual(list(model._indexes("plain")), [])
        self.assertIn("jsonb_path_ops", next(model._indexes("gin")))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__).resolve().parents[1] / "results" / "primary"
        if not (self.path / "manifest.json").exists():
            self.skipTest("saved evidence not present")

    def test_saved_runs_reproduce_comparison(self):
        results = self.path.parent
        with tempfile.TemporaryDirectory() as temp:
            changes = Path(temp) / "changes.csv"
            verify.compare(self.path, results / "repeat", changes)
            self.assertEqual(changes.read_bytes(), (results / "changes.csv").read_bytes())

    def test_report_rejects_missing_cell(self):
        data = verify.rows(self.path / "samples.csv")
        with (
            patch.object(
                report,
                "read_csv",
                return_value=[
                    row
                    for row in data
                    if not (row["design"] == "gin" and row["workload"] == "point")
                ],
            ),
            self.assertRaises(ValueError),
        ):
            report.load(self.path)

    def test_duplicate_sample_is_detected(self):
        real = verify.rows

        def damaged_csv(filename):
            records = real(filename)
            if filename.name == "samples.csv":
                records.insert(1, records[0])
            return records

        with (
            patch.object(verify, "rows", side_effect=damaged_csv),
            self.assertRaisesRegex(ValueError, "invalid observation"),
        ):
            verify.validate(self.path)

    def test_control_sql_must_match_generator(self):
        read = verify.read

        def altered_query(filename):
            data = read(filename)
            if filename.name == "controls.json":
                data["gin"]["broad"] = data["gin"]["selective"]
            return data

        with (
            patch.object(verify, "read", side_effect=altered_query),
            self.assertRaisesRegex(ValueError, "control SQL mismatch"),
        ):
            verify.validate(self.path)

    def test_changed_trace_is_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp)
            for name in ("manifest.json", "settings.json", "checks.json", "traces.json"):
                (copy / name).write_bytes((self.path / name).read_bytes())
            trace = verify.read(copy / "traces.json")
            trace["broad"].pop()
            (copy / "traces.json").write_text(json.dumps(trace))
            with self.assertRaisesRegex(ValueError, "trace digest"):
                verify.validate(copy)
