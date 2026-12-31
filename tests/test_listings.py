"""Corrupt copies of the saved listing study and refresh the outer seal."""

import gzip
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from statistics import median
from unittest.mock import patch

import evidence
import verify_listings as check
from presentation import listing_tables as lt

ROOT = Path(__file__).resolve().parents[1] / "results" / "listings"
PRIMARY = ROOT / "primary"
FILE = "evidence.json.gz"


class SeriesTests(unittest.TestCase):
    def test_duplicates_even_under_new_identity(self):
        def record(slot):
            values = dict.fromkeys(
                ("catalog", "traces", "pages", "proofs", "point_sha256"), slot == 3
            )
            return dict(
                **values,
                slot=slot,
                started=slot,
                run_id=slot,
                smoke=False,
                platform="",
                python="",
                hardware={},
                postgres="",
                settings={},
                blocks=[{"ns": [slot]}],
                resampling=[{"blocks": [{"ns": [slot]}]}],
            )

        for field in ("run_id", "started", "blocks", "resampling", "catalog"):
            runs = [record(i) for i in range(1, 4)]
            runs[2][field] = runs[0][field]
            with (
                self.subTest(field=field),
                patch.object(check, "validate", side_effect=runs),
                self.assertRaisesRegex(ValueError, "duplicate|replication"),
            ):
                check.series(ROOT)

    @unittest.skipUnless(
        all((ROOT / name / FILE).exists() for name in check.NAMES), "needs listing series"
    )
    def test_saved_series(self):
        self.assertEqual([m["slot"] for m in check.series(ROOT)], [1, 2, 3])


@unittest.skipUnless((PRIMARY / FILE).is_file(), "needs saved listing run")
class ListingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        shutil.copyfile(PRIMARY / "preflight.json", self.folder / "preflight.json")
        with gzip.open(PRIMARY / FILE, "rt") as f:
            self.data = json.load(f)
        del self.data["seal"]

    def reject(self, reason, core=None):
        data = dict(self.data, seal=evidence.identity(self.data))
        (self.folder / FILE).write_bytes(gzip.compress(json.dumps(data).encode(), compresslevel=1))
        with self.assertRaisesRegex(ValueError, reason):
            check.validate(self.folder, core)

    def test_page_summaries_keep_popular_brand_separate(self):
        for d in lt.LABELS:
            rare = []
            popular = []
            for b in self.data["blocks"]:
                if b["task"] == "page" and b["design"] == d:
                    for probe, ns in zip(b["probes"], b["ns"], strict=True):
                        (rare if probe <= 5 else popular).append(ns)
            self.assertEqual((len(rare), len(popular)), (40, 8))
            self.assertEqual(lt.latency(self.data, d, "page", "rare"), median(rare) / 1000)
            self.assertEqual(lt.latency(self.data, d, "page", "popular"), median(popular) / 1000)

    def test_replay_index_and_timed_events_align(self):
        records = list(lt.resamples(self.data))
        self.assertEqual(len(records), 12 * 5 * 7)
        for row in records:
            sample = self.data["resampling"][row["iteration"] - 1]
            block = next(
                b
                for b in sample["blocks"]
                if (b["design"], b["predicate"], b["mode"]) == row["arm"]
            )
            brands = [json.loads(p[0])["brand"] for p in self.data["traces"]["selective"]] + [
                1,
                4097,
            ]
            i = brands.index(row["brand"])
            self.assertEqual(row["ns"], block["ns"][i])
            indexes = [
                n["Index Name"]
                for n in check.verify.nodes(block["plans"][i]["Plan"])
                if "Index Name" in n
            ]
            self.assertEqual(row["index"], indexes[0] if indexes else "no index")

    def test_seed_replay(self):
        self.data["traces"]["selective"].reverse()
        self.reject("seeded trace")

    def test_ordered_page(self):
        self.data["pages"][-1]["rows"].reverse()
        self.reject("ordered page")

    def test_position(self):
        self.data["blocks"][0]["position"] += 1
        self.reject("schedule")

    def test_write_proofs(self):
        self.data["blocks"][-1]["proofs"].reverse()
        self.reject("block proofs")

    def test_prepared_mode(self):
        block = self.data["resampling"][0]["blocks"][0]
        block[block["mode"]] -= 1
        self.reject("plan mode")

    def test_same_table_wrong_probe(self):
        plans = self.data["resampling"][0]["count_plans"]
        plans[0], plans[1] = plans[1], plans[0]
        self.reject("plan predicate|count plan")

    def test_incompatible_plan_index(self):
        block = next(
            b
            for b in self.data["resampling"][0]["blocks"]
            if b["design"] == "mixed" and b["predicate"] == "scalar" and b["mode"] == "generic"
        )
        scan = next(
            n
            for n in check.verify.nodes(block["plans"][0]["Plan"])
            if n.get("Index Name") == "ordered_idx"
        )
        scan["Index Name"] = "document_idx"
        self.reject("incompatible GIN access")

    def test_histogram(self):
        self.data["resampling"][0]["histograms"]["mixed"]["interior"][0] += 1
        self.reject("histogram hits")

    def test_plan_replay_order(self):
        self.data["resampling"][0]["blocks"].reverse()
        self.reject("arm order")

    @unittest.skipUnless((ROOT.parent / "primary" / "manifest.json").is_file(), "needs paired core")
    def test_write_digest_inconsistent_with_core(self):
        for block in self.data["blocks"]:
            if block["task"] == "insert":
                block["canonical_digest"] = "0" * 64
        self.reject("core write", ROOT.parent / "primary")
