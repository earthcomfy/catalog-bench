import copy
import unittest
from collections import Counter
from itertools import pairwise, permutations
from pathlib import Path

import model
import report
import schedule
import verify
import workloads as w


class ScheduleTests(unittest.TestCase):
    def test_positions_and_directed_transitions_are_balanced(self):
        for seed in (48371, 219):
            for offset, task in enumerate(schedule.TASKS):
                with self.subTest(seed=seed, task=task):
                    orders = [
                        schedule.order(model.DESIGNS, trial, offset, seed)
                        for trial in range(schedule.TRIALS)
                    ]
                    for column in zip(*orders, strict=True):
                        self.assertCountEqual(column, model.DESIGNS)
                    self.assertCountEqual(
                        [pair for row in orders for pair in pairwise(row)],
                        permutations(model.DESIGNS, 2),
                    )

    def test_equal_lag_balanced_across_trials(self):
        for size, trials in [(2, 2), (4, 8), (5, 8)]:
            orders = [
                schedule.probes("broad" if size == 4 else "range", t, size, 219)
                for t in range(trials)
            ]
            for column in zip(*orders, strict=True):
                counts = Counter(column)
                self.assertEqual(set(column), set(range(1, size + 1)))
                self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)

    def test_shared_probe_order_and_warmups(self):
        trace = {
            k: range(100 if k in (*w.WRITES, "point") else 4 if k == "broad" else 5)
            for k in schedule.TASKS
        }
        blocks = list(schedule.expected(trace, schedule.TRIALS, 219))
        self.assertEqual(blocks, list(schedule.expected(trace, schedule.TRIALS, 219)))
        self.assertNotEqual(blocks, list(schedule.expected(trace, schedule.TRIALS, 220)))
        self.assertEqual(len(blocks), 512)
        width = len(model.DESIGNS)
        for i in range(0, len(blocks), width):
            group = blocks[i : i + width]
            task = group[0]["workload"]
            kind = (
                "same_query"
                if task in w.READS
                else "staged_lookup"
                if task == "insert"
                else "point"
            )
            timed = group[0]["timed"]
            self.assertCountEqual(timed, range(1, len(trace[task]) + 1))
            self.assertCountEqual([b["design"] for b in group], model.DESIGNS)
            for pos, b in enumerate(group, 1):
                self.assertEqual((b["workload"], b["trial"]), (task, group[0]["trial"]))
                self.assertEqual((b["position"], b["warm_kind"]), (pos, kind))
                self.assertEqual(b["warm"], timed)
                self.assertEqual(b["timed"], timed)
        for task in (*w.WRITES, "point"):
            orders = [b["timed"] for b in blocks if b["workload"] == task and b["position"] == 1]
            for column in zip(*orders, strict=True):
                self.assertEqual(len(set(column)), schedule.TRIALS)

    def test_report_counts_real_ids_including_smoke(self):
        for n, eligible, trials in ((10, 156, 2), (100, 15625, 8)):
            run = {
                "meta": {"trials": trials, "distribution": {"large_count": eligible}},
                "trace": {"large_update": [[i * 64] for i in range(1, n + 1)]},
            }
            self.assertIn(f"{n} distinct targets across {trials} trials", report.large_scope(run))
            self.assertIn(f"{eligible:,} eligible", report.large_scope(run))


class SavedOrderTests(unittest.TestCase):
    def test_order_and_labels(self):
        root = Path(__file__).resolve().parents[1]
        path = root / "results" / "primary"
        if not (path / "manifest.json").exists():
            path = root / "runs" / "smoke"
        if not (path / "manifest.json").exists():
            self.skipTest("run smoke or full first")
        m = verify.read(path / "manifest.json")
        ledger = verify.read(path / "order.json")
        trace, raw = verify.read(path / "traces.json"), verify.rows(path / "samples.csv")
        trials, seed = m["trials"], m["trace_seed"]
        verify.validate_schedule(ledger, trace, trials, raw, seed)
        for field in ("warm", "timed"):
            damaged = copy.deepcopy(ledger)
            b = next(b for b in damaged["blocks"] if b["workload"] == "range")
            b[field].reverse()
            with self.assertRaisesRegex(ValueError, "order mismatch"):
                verify.validate_schedule(damaged, trace, trials, raw, seed)
            b[field].pop()
            with self.assertRaisesRegex(ValueError, "order mismatch"):
                verify.validate_schedule(damaged, trace, trials, raw, seed)
        with self.assertRaisesRegex(ValueError, "order mismatch"):
            verify.validate_schedule(ledger, trace, trials, raw, seed + 1)
        row = next(r for r in raw if r["workload"] == "broad")
        row["probe"] = "99"
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            verify.validate_schedule(ledger, trace, trials, raw, seed)
        rendered = (path / "report.html").read_text()
        self.assertIn(report.large_scope({"meta": m, "trace": trace}), rendered)
        self.assertIn("order.json", rendered)
