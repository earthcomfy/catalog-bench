"""Offline corruption tests. Only temporary copies are ever modified."""

import csv
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evidence
import model
import report
import verify

RESULTS = Path(__file__).resolve().parents[1] / "results"
PRIMARY, REPEAT, VARIATION = (RESULTS / name for name in ("primary", "repeat", "variation"))


def reseal(folder, *names):
    """Refresh outer hashes so the test reaches the independent consistency checks."""
    manifest = folder / "manifest.json"
    meta = verify.read(manifest)
    del meta["seal"]
    for name in names:
        meta["artifacts"][name] = evidence.digest(folder / name)
    meta["seal"] = evidence.identity(meta)
    manifest.write_text(json.dumps(meta))


def write_rows(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


class SchemaTests(unittest.TestCase):
    def test_schema_parity(self):
        for d in ("rel", "expr", "hybrid", "flat", "generated", "hot"):
            indexes = list(model._indexes(d))
            self.assertEqual(len(indexes), 4)
            self.assertEqual(
                {sql.split()[2] for sql in indexes},
                {"price_idx", "brand_idx", "category_idx", "warranty_idx"},
            )
        self.assertEqual(list(model._indexes("plain")), [])
        self.assertIn("jsonb_path_ops", next(model._indexes("gin")))

    def test_nanosecond_medians_and_nearest_rank(self):
        def stats(values):
            return next(
                evidence.summary(
                    {"workload": "point", "design": "rel", "trial": 1, "ns": n} for n in values
                )
            )

        self.assertEqual(stats([9000, 1000, 2001, 2000])["median_us"], 2.0005)
        self.assertEqual(stats(range(1, 100))["p95_us"], "")
        self.assertEqual(stats(range(1, 101))["p95_us"], 0.095)
        self.assertEqual(stats(range(1, 102))["p95_us"], 0.096)


@unittest.skipUnless((PRIMARY / "manifest.json").is_file(), "needs saved evidence")
class EvidenceTests(unittest.TestCase):
    def scratch(self, source=PRIMARY):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return shutil.copytree(source, Path(temp.name) / source.name)

    def test_missing_write_digests(self):
        folder = self.scratch()
        path = folder / "checks.json"
        obj = verify.read(path)
        for group in obj["writes"].values():
            for record in group.values():
                del record["sha256"]
        path.write_text(json.dumps(obj))
        reseal(folder, path.name)
        with self.assertRaisesRegex(ValueError, "write mismatch"):
            verify.validate(folder)

    def test_settings_after_resealing(self):
        folder = self.scratch()
        path = folder / "settings.json"
        cfg = verify.read(path)
        for key, bad in (
            ("transaction_isolation", "serializable"),
            ("listen_addresses", "*"),
            ("unix_socket_permissions", "0777"),
        ):
            path.write_text(json.dumps({**cfg, key: bad}))
            reseal(folder, path.name)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "server settings"):
                verify.validate(folder)

    def test_wrong_index_key_and_negative_counter(self):
        for name, why in (
            ("indexes.csv", "index definition"),
            ("write-cost.csv", "write counters"),
        ):
            folder = self.scratch()
            path = folder / name
            records = verify.rows(path)
            if name == "indexes.csv":
                r = next(r for r in records if r["design"] == "expr" and r["index"] == "brand_idx")
                r["definition"] = r["definition"].replace("'brand'", "'price'")
            else:
                records[0].update(hot_updated="-1", new_page="1")
            write_rows(path, records)
            reseal(folder, name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, why):
                verify.validate(folder)

    def test_background_maintenance_evidence(self):
        data = verify.maintenance(RESULTS / "sustained")
        self.assertEqual(len(data["arms"]), 4)
        self.assertTrue(all(b["measured"]["autovacuums"] > 0 for b in data["arms"]))

    def test_maintenance_continuity(self):
        for issue in ("wal", "samples"):
            path = self.scratch(RESULTS / "sustained")
            m = verify.read(path / "manifest.json")
            del m["seal"]
            measured = m["arms"][0]["measured"]
            if issue == "wal":
                measured["before"]["wal"] = 1
                measured["wal_bytes"] = measured["after"]["wal"] - 1
            else:
                measured["samples"] = []
            m["seal"] = evidence.identity(m)
            (path / "manifest.json").write_text(json.dumps(m))
            with self.subTest(issue=issue), self.assertRaisesRegex(ValueError, "maintenance"):
                verify.maintenance(path)

    def test_saved_runs_reproduce_comparison(self):
        with tempfile.TemporaryDirectory() as temp:
            changes = Path(temp) / "changes.csv"
            verify.compare(PRIMARY, REPEAT, changes)
            self.assertEqual(changes.read_bytes(), (RESULTS / "changes.csv").read_bytes())

    def test_identical_run_and_directory_alias_are_rejected(self):
        folder = self.scratch()
        alias = folder.with_name("alias")
        alias.symlink_to(folder, target_is_directory=True)
        for other in (folder, alias, PRIMARY):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "duplicate run_id"):
                verify.distinct((folder, other))

    def test_reusing_samples_under_a_new_identity_is_rejected(self):
        other = self.scratch(REPEAT)
        for name in ("samples.csv", "summary.csv"):
            shutil.copyfile(PRIMARY / name, other / name)
        reseal(other, "samples.csv", "summary.csv")
        with self.assertRaisesRegex(ValueError, "duplicate stream"):
            verify.compare(PRIMARY, other)

    def test_duplicate_latencies_survive_csv_and_gap_changes(self):
        other = self.scratch(REPEAT)
        path = other / "samples.csv"
        records = verify.rows(PRIMARY / path.name)
        for change_gap in (False, True):
            if change_gap:
                records[0]["gap_ns"] = str(int(records[0]["gap_ns"]) + 1)
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=records[0], quoting=csv.QUOTE_ALL)
                writer.writeheader()
                writer.writerows(records)
            reseal(other, path.name)
            self.assertNotEqual(verify.digest(path), verify.digest(PRIMARY / path.name))
            with (
                self.subTest(change_gap=change_gap),
                self.assertRaisesRegex(ValueError, "duplicate stream"),
            ):
                verify.distinct((PRIMARY, other))

    def test_csv_output_cannot_alias_input(self):
        first, second = self.scratch(), self.scratch(REPEAT)
        samples = second / "samples.csv"
        before = samples.read_bytes()
        soft, hard = second.parent / "soft.csv", second.parent / "hard.csv"
        soft.symlink_to(samples)
        hard.hardlink_to(samples)
        # Isolate output checks from the large concurrent workload replay.
        with patch.object(verify, "validate", return_value={("rel", "point"): 1}):
            for dest in (first / "new.csv", samples, soft, hard):
                with self.subTest(dest=dest), self.assertRaisesRegex(ValueError, "unsafe CSV"):
                    verify.compare(first, second, dest)
        self.assertEqual(samples.read_bytes(), before)
        self.assertFalse((first / "new.csv").exists())

    def test_report_rejects_missing_cell(self):
        folder = self.scratch()
        rows = verify.rows(folder / "samples.csv")
        kept = [r for r in rows if (r["design"], r["workload"]) != ("gin", "point")]
        write_rows(folder / "samples.csv", kept)
        reseal(folder, "samples.csv")
        with self.assertRaisesRegex(ValueError, "sample identity mismatch"):
            report.load(folder)

    def test_duplicate_sample_is_detected(self):
        folder = self.scratch()
        rows = verify.rows(folder / "samples.csv")
        rows.insert(1, rows[0])
        write_rows(folder / "samples.csv", rows)
        reseal(folder, "samples.csv")
        with self.assertRaisesRegex(ValueError, "sample identity mismatch"):
            verify.validate(folder)

    def test_control_sql_must_match_generator(self):
        folder = self.scratch()
        controls = verify.read(folder / "controls.json")
        controls["gin"]["broad"] = controls["gin"]["selective"]
        (folder / "controls.json").write_text(json.dumps(controls))
        reseal(folder, "controls.json")
        with self.assertRaisesRegex(ValueError, "control SQL mismatch"):
            verify.validate(folder)

    def test_changed_trace_is_detected(self):
        folder = self.scratch()
        trace = verify.read(folder / "traces.json")
        trace["broad"].pop()
        (folder / "traces.json").write_text(json.dumps(trace))
        with self.assertRaisesRegex(ValueError, "artifact mismatch traces"):
            verify.validate(folder)
        reseal(folder, "traces.json")
        with self.assertRaisesRegex(ValueError, "trace digest"):
            verify.validate(folder)

    def test_seeded_trace_even_with_refreshed_checksums(self):
        folder = self.scratch()
        path = folder / "traces.json"
        manifest = folder / "manifest.json"
        for task in ("large_update", "update", "point", "range", "insert", "selective"):
            trace = verify.read(PRIMARY / path.name)
            probes = trace[task]
            if task == "large_update":
                probes[1:] = trace["update"][1:]
            else:
                # Preserve all domains, lengths, first probes and uniqueness.
                probes[-1], probes[-2] = probes[-2], probes[-1]
            path.write_text(json.dumps(trace))
            meta = verify.read(manifest)
            meta["checksums"]["traces"] = verify.digest(path)
            manifest.write_text(json.dumps(meta))
            reseal(folder, path.name)
            with self.subTest(task=task), self.assertRaisesRegex(ValueError, "seeded trace"):
                verify.validate(folder)

    def test_altered_settings_are_rejected_after_resealing(self):
        folder = self.scratch()
        settings = verify.read(folder / "settings.json")
        settings["jit"] = "on"
        (folder / "settings.json").write_text(json.dumps(settings))
        reseal(folder, "settings.json")
        with self.assertRaisesRegex(ValueError, "server settings"):
            verify.validate(folder)

    def test_swap_plans_and_recompute_index(self):
        folder = self.scratch()
        names = [evidence.plan_name(d, "point", 1) for d in ("gin", "plain")]
        a, b = (folder / name for name in names)
        left, right = a.read_bytes(), b.read_bytes()
        a.write_bytes(right)
        b.write_bytes(left)
        reseal(folder, *names)
        with self.assertRaisesRegex(ValueError, "plan binding"):
            verify.validate(folder)
        index = verify.read(folder / "plan-index.json")
        for name in names:
            index[name]["sha256"] = evidence.digest(folder / name)
        (folder / "plan-index.json").write_text(json.dumps(index))
        reseal(folder, "plan-index.json")
        with self.assertRaisesRegex(ValueError, "plan target"):
            verify.validate(folder)

    def test_changed_probe_parameters_fail_plan_binding(self):
        folder = self.scratch()
        index = verify.read(folder / "plan-index.json")
        index["plans/gin-selective.json"]["params"] = index["plans/gin-selective-p2.json"]["params"]
        (folder / "plan-index.json").write_text(json.dumps(index))
        reseal(folder, "plan-index.json")
        with self.assertRaisesRegex(ValueError, "plan binding"):
            verify.validate(folder)

    def test_same_relation_plan_swaps_after_reindexing(self):
        for a, b in (
            ("gin-selective", "gin-selective-control"),
            ("expr-nested", "expr-nested-control"),
            ("plain-broad", "plain-broad-control"),
            ("flat-update", "flat-large_update"),
        ):
            folder = self.scratch()
            index = verify.read(folder / "plan-index.json")
            names = [f"plans/{stem}.json" for stem in (a, b)]
            for name, other in zip(names, reversed(names), strict=True):
                shutil.copyfile(PRIMARY / other, folder / name)
                index[name]["sha256"] = verify.digest(folder / name)
            (folder / "plan-index.json").write_text(json.dumps(index))
            reseal(folder, *names, "plan-index.json")
            with self.subTest(plan=a), self.assertRaisesRegex(ValueError, "plan predicate"):
                verify.validate(folder)
