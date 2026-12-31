import csv
import math
import shutil
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from statistics import median
from urllib.parse import unquote
from xml.etree import ElementTree

import evidence
import report
import verify
from presentation import figures
from tests.test_evidence import reseal, write_rows

ROOT = Path(__file__).resolve().parents[1]
PRIMARY = ROOT / "results" / "primary"
REPEAT = ROOT / "results" / "repeat"
VARIATION = ROOT / "results" / "variation"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = set()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if href and not href.startswith("#"):
            self.files.add(unquote(href))


class RankingTests(unittest.TestCase):
    def test_exact_ties_and_changed_winners(self):
        names = list(report.DESIGNS)
        stats = {}
        for task, order in (("point", names), ("selective", reversed(names))):
            for i, d in enumerate(order):
                stats[d, task] = {"median_us": 10 + i, "n": 2, "trials": 2, "p95_us": ""}
        run = {
            "stats": stats,
            "meta": {
                "trials": 2,
                "rows": 10000,
                "version": "PostgreSQL 17.12",
                "smoke": True,
                "run_id": "a1234567",
            },
            "checks": {"reads": {"rel": {"selective": [1, 2]}}},
            "trace": {"point": [[1], [2]]},
            "trial_values": {k: [cell["median_us"]] * 2 for k, cell in stats.items()},
        }
        self.assertTrue(figures.reversed_order(run))
        first, second, third = names[:3]
        stats[second, "point"]["median_us"] = stats[first, "point"]["median_us"]
        run["trial_values"][second, "point"][1] = run["trial_values"][first, "point"][1]
        self.assertFalse(figures.reversed_order(run))
        self.assertEqual(figures.reversal_count([run]), (1, 2))
        board = report.ranking([run], "point", 0)
        self.assertEqual(board.count('class="time win"'), 2)
        self.assertEqual(board.count("<span>01</span>"), 2)
        self.assertNotIn("<span>02</span>", board)
        self.assertIn("<span>03</span>", board)
        # Visually rounded labels can agree while the underlying medians differ.
        stats[third, "point"]["median_us"] = 9.9995
        board = report.ranking([run], "point", 0)
        self.assertEqual(board.count('class="time win"'), 1)
        self.assertLess(
            board.index(f'data-design="{third}"'), board.index(f'data-design="{first}"')
        )
        share = ElementTree.fromstring(figures.share_chart(run))
        self.assertEqual(share.find(".//{*}rect[@data-design]").get("data-design"), third)


@unittest.skipUnless((PRIMARY / "manifest.json").is_file(), "needs saved evidence")
class RenderSafetyTests(unittest.TestCase):
    def test_missing_trial_does_not_change_any_output(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = shutil.copytree(PRIMARY, Path(temp) / "primary")
            loaded = report.load(folder)
            rows = verify.rows(folder / "samples.csv")
            kept = [
                r
                for r in rows
                if (r["design"], r["workload"], r["trial"]) != ("plain", "point", "1")
            ]
            self.assertLess(len(kept), len(rows))
            write_rows(folder / "samples.csv", kept)
            write_rows(folder / "summary.csv", list(evidence.summary(kept)))
            reseal(folder, "samples.csv", "summary.csv")
            for name in ("report.html", "share.svg", "matrix.svg"):
                (folder / name).write_text("previous output")

            def snapshot():
                return {
                    p.relative_to(folder): evidence.digest(p)
                    for p in folder.rglob("*")
                    if p.is_file()
                }

            before = snapshot()
            with self.assertRaisesRegex(ValueError, "sample identity mismatch"):
                report.render(loaded)
            self.assertEqual(snapshot(), before)

    def test_report_output_cannot_alias_input(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = shutil.copytree(PRIMARY, Path(temp) / "primary")
            samples, dest = folder / "samples.csv", folder / "matrix.svg"
            before = samples.read_bytes()
            for create in (dest.symlink_to, dest.hardlink_to):
                dest.unlink(missing_ok=True)
                create(samples)
                with self.assertRaisesRegex(ValueError, "Unsafe report destination"):
                    report.render(folder)
                self.assertEqual(samples.read_bytes(), before)


@unittest.skipUnless((VARIATION / "samples.csv").is_file(), "needs all three recorded runs")
class PublicationTests(unittest.TestCase):
    def test_generated_artifacts_match_release(self):
        files = ("report.html", "share.svg", "matrix.svg")
        for name in files:
            with self.subTest(name=name):
                self.assertNotIn("@@", (PRIMARY / name).read_text())
        links = Links()
        links.feed((PRIMARY / "report.html").read_text())
        for href in links.files:
            self.assertTrue((PRIMARY / href).is_file(), href)
        destinations = {(PRIMARY / href).resolve() for href in links.files}
        for folder in (PRIMARY, REPEAT, VARIATION):
            self.assertIn(folder / "samples.csv", destinations)
        with tempfile.TemporaryDirectory() as temp:
            primary, repeat, variation = (
                shutil.copytree(src, Path(temp) / src.name) for src in (PRIMARY, REPEAT, VARIATION)
            )
            for target in (primary, variation):
                for name in files:
                    (target / name).unlink()
            before = {p.name: evidence.digest(p) for p in repeat.iterdir() if p.is_file()}
            sustained = shutil.copytree(PRIMARY.parent / "sustained", Path(temp) / "sustained")
            listing = shutil.copytree(PRIMARY.parent / "listings", Path(temp) / "listings")
            updates = shutil.copytree(
                PRIMARY.parent / "review-updates", Path(temp) / "review-updates"
            )
            report.render(primary, repeat, variation, sustained, listing, updates)
            self.assertEqual(
                before, {p.name: evidence.digest(p) for p in repeat.iterdir() if p.is_file()}
            )
            for target, original in ((primary, PRIMARY), (variation, VARIATION)):
                for name in files:
                    text = (target / name).read_text()
                    if name == "report.html":
                        text = text.replace(
                            report._base(ROOT, target), report._base(ROOT, original)
                        )
                    self.assertEqual(text, (original / name).read_text(), name)
            report.render(primary)
            page = (primary / "report.html").read_text()
            self.assertNotIn("@@", page)
            self.assertIn('data-runs="1"', page)
            self.assertNotIn('data-run="1"', page)
            self.assertNotIn('id="variation"', page)

    @classmethod
    def setUpClass(cls):
        cls.values = {}
        for run, folder in enumerate((PRIMARY, REPEAT)):
            with (folder / "samples.csv").open(newline="") as stream:
                for r in csv.DictReader(stream):
                    key = (run, r["workload"], r["design"])
                    for trial in (None, int(r["trial"])):
                        cls.values.setdefault((*key, trial), []).append(int(r["ns"]))

    def times(self, run, task, trial=None):
        return {d: median(self.values[run, task, d, trial]) / 1000 for d in report.DESIGNS}

    def test_rankings_and_matched_trials(self):
        def reversed_pair(run, trial=None):
            data = [self.times(run, task, trial) for task in ("point", "selective")]
            if any(len(set(group.values())) < len(group) for group in data):
                return False
            first, second = data
            return sorted(first, key=first.get) == sorted(second, key=second.get, reverse=True)

        runs = [report.load(folder) for folder in (PRIMARY, REPEAT)]
        pairs = []
        for i, run in enumerate(runs):
            self.assertEqual(figures.reversed_order(run), reversed_pair(i))
            for trial in range(1, run["meta"]["trials"] + 1):
                pairs.append(reversed_pair(i, trial))
                self.assertEqual(figures.reversed_order(run, trial - 1), pairs[-1])
        self.assertEqual(figures.reversal_count(runs), (sum(pairs), len(pairs)))

    def test_chart_labels_and_linear_scale(self):
        svg = ElementTree.parse(PRIMARY / "share.svg")
        labels = {(int(n.get("x")), int(n.get("y"))): n.text for n in svg.findall(".//{*}text")}
        bars = svg.findall(".//{*}rect[@data-design]")
        self.assertEqual(len(bars), 2 * len(report.DESIGNS))
        for group, task in enumerate(("point", "selective")):
            data = self.times(0, task)
            for i, d in enumerate(sorted(data, key=data.get)):
                bar = bars[group * len(report.DESIGNS) + i]
                self.assertEqual(bar.get("data-design"), d)
                self.assertAlmostEqual(float(bar.get("width")) / 427, min(data.values()) / data[d])
                y = 344 + 495 * group + 50 * i
                self.assertEqual(labels[56, y], report.DESIGNS[d][0])
                value = data[d]
                self.assertEqual(
                    labels[1143, y], (f"{value:,.0f}" if value >= 1000 else f"{value:.1f}") + " µs"
                )

    def test_ranked_views_match_individual_samples(self):
        html = (PRIMARY / "report.html").read_text()
        self.assertEqual(html.count('class="board"'), 24)
        for run in (0, 1):
            for task in report.WORKLOADS:
                medians = self.times(run, task)
                table = html.split(f'data-work="{task}" data-mode="{run}"', 1)[1].split(
                    "<template>", 1
                )[0]
                rows = table.split('data-design="')[1:]
                self.assertEqual(len(rows), len(report.DESIGNS))
                for d, row in zip(sorted(medians, key=medians.get), rows, strict=True):
                    self.assertTrue(row.startswith(f'{d}"'))
                    self.assertIn(f"--width:{100 * min(medians.values()) / medians[d]:.8f}%", row)
                    self.assertIn(report.micros(medians[d]), row)
                    values = sorted(self.values[run, task, d, None])
                    p95 = (
                        values[math.ceil(0.95 * len(values)) - 1] / 1000
                        if len(values) >= 100
                        else None
                    )
                    self.assertIn(f"P95</small>{report.micros(p95)}", row)

    def test_matrix_cells_and_underlines(self):
        matrix = ElementTree.parse(PRIMARY / "matrix.svg")
        labels = {(int(n.get("x")), int(n.get("y"))): n.text for n in matrix.findall(".//{*}text")}
        actual = {
            (int(n.get("x")), int(n.get("y")), n.get("fill"))
            for n in matrix.findall(".//{*}rect")
            if n.get("x")
        }
        expected = set()
        for row, (task, (label, _)) in enumerate(report.WORKLOADS.items()):
            y = 468 + row * 85
            self.assertEqual(labels[72, y], label)
            scale = 1000 if task in ("selective", "broad", "nested", "range") else 1
            self.assertEqual(labels[475, y], "ms" if scale == 1000 else "µs")
            for run in (0, 1):
                data = self.times(run, task)
                for col, (design, (name, _)) in enumerate(report.DESIGNS.items()):
                    center = 630 + 266 * col
                    self.assertEqual(labels[center, 391], name)
                    x = center + (-62 if run == 0 else 62)
                    self.assertEqual(labels[x, y], f"{data[design] / scale:.3g}")
                    if data[design] == min(data.values()):
                        expected.add((x - 48, y + 14, "#f28a64"))
        self.assertEqual(actual, expected)
