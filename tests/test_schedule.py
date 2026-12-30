import copy
import unittest
from collections import Counter
from pathlib import Path

import model
import report
import schedule
import verify
import workloads as w


class ScheduleTests(unittest.TestCase):
    def test_equal_lag_balanced_across_trials(self):
        for size, trials in [(2, 2), (4, 5), (5, 5)]:
            orders = [
                schedule.probes("broad" if size == 4 else "range", t, size) for t in range(trials)
            ]
            for row in orders:
                self.assertEqual(sorted(row), list(range(1, size + 1)))
                self.assertNotEqual(row[-1], row[0])
                seq = row + row
                for p in row:
                    positions = [i for i, n in enumerate(seq) if n == p]
                    self.assertEqual(positions[1] - positions[0], size)
            for column in zip(*orders, strict=True):
                self.assertEqual(len(set(column)), size)
                self.assertLessEqual(max(Counter(column).values()), 2)
            if size == 5:
                for probe in range(1, 6):
                    for design in model.DESIGNS:
                        design_slots = [
                            schedule.order(model.DESIGNS, t, 0).index(design) for t in range(5)
                        ]
                        slots = [r.index(probe) for r in orders]
                        covariance = sum(
                            (x - 2) * (y - 2) for x, y in zip(slots, design_slots, strict=True)
                        )
                        self.assertLessEqual(abs(covariance), 6)

    def test_same_parameter_order_for_every_design(self):
        trace = {k: list(range(4 if k == "broad" else 5)) for k in w.READS + w.WRITES}
        blocks = list(schedule.expected(trace, 5))
        self.assertEqual(len(blocks), 200)
        for i in range(0, len(blocks), 5):
            group = blocks[i : i + 5]
            self.assertEqual({b["design"] for b in group}, set(model.DESIGNS))
            for b in group:
                self.assertEqual(b["warm"], group[0]["timed"])
                self.assertEqual(b["timed"], group[0]["timed"])

    def test_report_counts_real_ids_including_smoke(self):
        for n, eligible, trials in ((10, 156, 2), (100, 15625, 5)):
            run = {
                "meta": {"trials": trials, "distribution": {"large_count": eligible}},
                "trace": {"large_update": [[i * 64] for i in range(1, n + 1)]},
            }
            self.assertIn(f"{n} distinct targets across {trials} trials", report.large_scope(run))
            self.assertIn(f"{eligible:,} eligible", report.large_scope(run))


class SavedOrderTests(unittest.TestCase):
    def test_order_and_labels(self):
        path = Path(__file__).resolve().parents[1] / "results" / "primary"
        if not (path / "manifest.json").exists():
            path = Path(__file__).resolve().parents[1] / "runs" / "smoke"
        if not (path / "manifest.json").exists():
            self.skipTest("run smoke or full first")
        m = verify.read(path / "manifest.json")
        ledger = verify.read(path / "order.json")
        trace, raw = verify.read(path / "traces.json"), verify.rows(path / "samples.csv")
        trials = m["trials"]
        verify.validate_schedule(ledger, trace, trials, raw)
        for field in ("warm", "timed"):
            damaged = copy.deepcopy(ledger)
            b = next(b for b in damaged["blocks"] if b["workload"] == "range")
            b[field].reverse()
            with self.assertRaisesRegex(ValueError, "order mismatch"):
                verify.validate_schedule(damaged, trace, trials, raw)
            b[field].pop()
            with self.assertRaisesRegex(ValueError, "order mismatch"):
                verify.validate_schedule(damaged, trace, trials, raw)
        row = next(r for r in raw if r["workload"] == "broad")
        row["probe"] = "99"
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            verify.validate_schedule(ledger, trace, trials, raw)
        rendered = (path / "report.html").read_text()
        self.assertIn(report.large_scope(report.load(path)), rendered)
        self.assertIn("order.json", rendered)
