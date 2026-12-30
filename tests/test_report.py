import csv
import math
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from statistics import median
from xml.etree import ElementTree

import report

ROOT = Path(__file__).resolve().parents[1]
PRIMARY = ROOT / "results" / "primary"
REPEAT = ROOT / "results" / "repeat"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = set()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if href and not href.startswith("#"):
            self.files.add(href)


@unittest.skipUnless((REPEAT / "samples.csv").is_file(), "needs both recorded runs")
class PublicationTests(unittest.TestCase):
    def test_generated_artifacts_match_release(self):
        for name in ("report.html", "share.svg", "matrix.svg"):
            with self.subTest(name=name):
                self.assertNotIn("@@", (PRIMARY / name).read_text())
        links = Links()
        links.feed((PRIMARY / "report.html").read_text())
        for href in links.files:
            self.assertTrue((PRIMARY / href).is_file(), href)
        destinations = {(PRIMARY / href).resolve() for href in links.files}
        for folder in (PRIMARY, REPEAT):
            self.assertIn(folder / "samples.csv", destinations)
        with tempfile.TemporaryDirectory() as temp:
            run, repeat = report.load(PRIMARY), report.load(REPEAT)
            run["path"], repeat["path"] = Path(temp), Path(temp) / "repeat"
            repeat["path"].mkdir()
            report.render(run, repeat)
            for name in ("share.svg", "matrix.svg", "summary.csv"):
                self.assertEqual((Path(temp) / name).read_bytes(), (PRIMARY / name).read_bytes())
            report.render(run)
            page = (Path(temp) / "report.html").read_text()
            self.assertNotIn("@@", page)
            self.assertIn('data-runs="1"', page)
            self.assertNotIn("Run 2", page)

    def test_ranking_tracks_ties_and_changed_winners(self):
        run = report.load(PRIMARY)
        run["stats"]["gin", "point"]["median_us"] = run["stats"]["plain", "point"]["median_us"]
        self.assertFalse(report.reversed_order(run))
        board = report.ranking([run], "point", 0)
        self.assertEqual(board.count('class="time win"'), 2)
        run["stats"]["rel", "point"]["median_us"] = 10.25
        self.assertTrue(
            report.ranking([run], "point", 0).index('data-design="rel"')
            < board.index('data-design="rel"')
        )
        share = ElementTree.fromstring(report.share_chart(run))
        self.assertEqual(share.find(".//{*}rect[@data-design]").get("data-design"), "rel")

    @classmethod
    def setUpClass(cls):
        cls.values = {}
        for run, folder in enumerate((PRIMARY, REPEAT)):
            with (folder / "samples.csv").open(newline="") as stream:
                for r in csv.DictReader(stream):
                    key = (run, r["workload"], r["design"])
                    for trial in (None, int(r["trial"])):
                        cls.values.setdefault((*key, trial), []).append(float(r["us"]))

    def times(self, run, task, trial=None):
        return {d: median(self.values[run, task, d, trial]) for d in report.DESIGNS}

    def test_rankings_and_matched_trials(self):
        def order(run, task, trial=None):
            data = self.times(run, task, trial)
            self.assertEqual(len(set(data.values())), len(data))
            return sorted(data, key=data.get)

        pairs = 0
        for run in (0, 1):
            self.assertEqual(order(run, "point"), order(run, "selective")[::-1])
            for trial in range(1, 6):
                pairs += order(run, "point", trial) == order(run, "selective", trial)[::-1]
        self.assertEqual(pairs, 1)
        self.assertIn(f"{pairs} of 10", (PRIMARY / "report.html").read_text())

    def test_chart_labels_and_linear_scale(self):
        svg = ElementTree.parse(PRIMARY / "share.svg")
        labels = {(int(n.get("x")), int(n.get("y"))): n.text for n in svg.findall(".//{*}text")}
        bars = svg.findall(".//{*}rect[@data-design]")
        self.assertEqual(len(bars), 10)
        for group, task in enumerate(("point", "selective")):
            data = self.times(0, task)
            for i, d in enumerate(sorted(data, key=data.get)):
                bar = bars[group * 5 + i]
                self.assertEqual(bar.get("data-design"), d)
                self.assertAlmostEqual(float(bar.get("width")) / 487, min(data.values()) / data[d])
                y = 425 + 499 * group + 72 * i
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
                self.assertEqual(len(rows), 5)
                for d, row in zip(sorted(medians, key=medians.get), rows, strict=True):
                    self.assertTrue(row.startswith(f'{d}"'))
                    self.assertIn(f"--width:{100 * min(medians.values()) / medians[d]:.8f}%", row)
                    self.assertIn(report.micros(medians[d]), row)
                    values = sorted(self.values[run, task, d, None])
                    p95 = values[math.ceil(0.95 * len(values)) - 1] if len(values) >= 100 else None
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
