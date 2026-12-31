"""Offline checks for mixed workload evidence."""

import csv
import gzip
import json
import tempfile
import unittest
from pathlib import Path

import service as s


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.meta = {"trace_seed": 1, "rows": 10000, "smoke": True}
        traces = {"selective": [['{"brand": 321}']]}
        (self.folder / "traces.json").write_text(json.dumps(traces))
        checks = {"reads": {"rel": {"selective": [2]}}}
        (self.folder / "checks.json").write_text(json.dumps(checks))
        self.data, self.events = self.make_arm(traces, False)
        self.paced, self.paced_events = self.make_arm(traces, True)
        self.streams = s._streams(self.data["config"])

    @staticmethod
    def make_arm(traces, paced):
        config = s._config(1, True, 10000, traces, paced)
        streams = s._streams(config)
        events = [s.HEADER]
        data = {"config": config, "pgstattuple": True, "designs": {}}
        for d in config["order"]:
            rows = []
            for client, calls in enumerate(streams):
                for seq, (op, i) in enumerate(calls):
                    target = s._target(config, client, seq)
                    lag = 1_000_000 if paced else None
                    start = target + lag if paced else seq * 20 + client
                    row = (op, i, start, 10, 5 if op == "five" else 1, target, lag, "ok")
                    events.append([d, client, seq, *row])
                    rows.append(row)
            before = {
                "updates": 0,
                "hot": 0,
                "new_page": 0,
                "wal": 1,
                "bytes": 4096,
                "dead_tuples": 0,
                **dict.fromkeys(s.MAINTENANCE, 0),
            }
            updates = s._updates(streams)
            after = {
                **before,
                "updates": updates.total(),
                "hot": 60,
                "new_page": updates.total() - 60,
                "wal": 21,
            }
            final = {**after, "vacuum_count": 1}
            result = {
                "before": before,
                "after": after,
                "final": final,
                "summary": s._summary(rows, config),
                "churned": {"count": 2, "ns": 12},
                "vacuumed": {"count": 2, "ns": 7},
                "rows": 10000,
                "sha256": "a" * 64,
                "checked": len(updates),
                "pending_samples": [],
                "vacuum_ns": 90,
                "wal_bytes": 20,
            }
            if d == "gin":
                before["pending"] = final["pending"] = [0, 0]
                after["pending"] = [5, updates.total()]
                result.update(clean_ns=80, clean_pages=5, cleaned={"count": 2, "ns": 8})
            data["designs"][d] = result
        return data, events

    def validate(self):
        for name, data, events in (
            ("service", self.data, self.events),
            ("paced", self.paced, self.paced_events),
        ):
            (self.folder / f"{name}.json").write_text(json.dumps(data))
            with gzip.open(self.folder / f"{name}.csv.gz", "wt", newline="") as f:
                csv.writer(f).writerows(events)
        return s.validate(self.folder, self.meta)

    def test_paced_roundtrip(self):
        self.validate()
        summary = self.paced["designs"]["plain"]["summary"]
        self.assertEqual(summary["elapsed_ns"], 100_500_010)
        self.assertEqual(summary["lag"]["p95_ns"], 1_000_000)
        self.assertEqual(summary["scheduled_to_finish"]["p95_ns"], 1_000_010)
        self.assertEqual(summary["late_one_period"], 200)
        self.assertEqual(self.paced_events[101][8], 500_000)

    def test_bad_schedule(self):
        self.paced_events[2][8] += 1
        self.paced_events[2][9] -= 1
        with self.assertRaisesRegex(ValueError, "arrival"):
            self.validate()

    def test_bad_lag(self):
        self.paced_events[1][9] = 0
        with self.assertRaisesRegex(ValueError, "lag"):
            self.validate()

    def test_failed_call(self):
        self.paced_events[1][10] = "failed"
        with self.assertRaisesRegex(ValueError, "outcome"):
            self.validate()

    def test_no_vacuum(self):
        self.paced["designs"]["flat"]["final"]["vacuum_count"] = 0
        with self.assertRaisesRegex(ValueError, "manual VACUUM"):
            self.validate()

    def test_autovacuum_on_closed_clone(self):
        self.data["designs"]["rel"]["final"]["autovacuum_count"] = 1
        with self.assertRaisesRegex(ValueError, "automatic maintenance"):
            self.validate()

    def test_paced_background_cleanup(self):
        gin = self.paced["designs"]["gin"]
        gin["final"]["autovacuum_count"] = 1
        gin["clean_pages"] = 0
        self.validate()

    def test_roundtrip(self):
        self.assertEqual(self.validate(), self.data)
        summary = self.data["designs"]["plain"]["summary"]
        self.assertEqual(summary["elapsed_ns"], 1993)
        self.assertEqual(summary["ops_s"], round(400e9 / 1993, 3))
        self.assertEqual([x["calls"] for x in summary["intervals"]], [100] * 4)
        counts = s._updates(self.streams)
        self.assertEqual(counts.total(), 200)
        self.assertEqual(max(counts.values()), 100)
        self.assertFalse(
            any(i in counts for calls in self.streams for op, i in calls if op == "point")
        )

    def test_missing_event(self):
        self.events.pop()
        with self.assertRaisesRegex(ValueError, "truncated"):
            self.validate()

    def test_swapped_events(self):
        self.events[2], self.events[1] = self.events[1], self.events[2]
        with self.assertRaisesRegex(ValueError, "identity"):
            self.validate()

    def test_overlapping_calls(self):
        self.events[1][6] = 100
        with self.assertRaisesRegex(ValueError, "outcome"):
            self.validate()

    def test_changed_summary(self):
        self.data["designs"]["hot"]["summary"]["errors"] = False
        with self.assertRaisesRegex(ValueError, "latencies"):
            self.validate()

    def test_missing_commit(self):
        self.data["designs"]["rel"]["after"].update(updates=199, hot=59)
        with self.assertRaisesRegex(ValueError, "increments"):
            self.validate()

    def test_pending_pages(self):
        self.data["designs"]["gin"]["clean_pages"] = 42
        with self.assertRaisesRegex(ValueError, "cleanup"):
            self.validate()
