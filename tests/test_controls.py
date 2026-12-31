"""Offline checks for the targeted experiments."""

import unittest
from copy import deepcopy

import controls
import model

TRACES = {"point": [[1], [40000]], "selective": [['{"brand": 100}']]}


def fixture():
    blocks = []
    for _, arms in controls._schedule(TRACES, 37, False):
        for b in arms:
            study = b["study"]
            matches = 0 if b["variant"] == "absent" else 2
            count = study not in ("page", "point", "projection")
            table = "electronics" if study == "connector" and b["design"] == "rel" else "products"
            scan = {
                "Schema": "rel" if b["design"] == "directed" else b["design"],
                "Relation Name": table,
                "Actual Rows": matches,
            }
            root = {
                "Node Type": "Aggregate" if count else "Limit",
                "Actual Loops": 1,
                "Actual Rows": matches if study == "page" else 1,
                "Shared Hit Blocks": 1,
                "Shared Read Blocks": 0,
                "Plans": [scan],
            }
            b.update(
                plan={"Plan": root},
                matches=matches,
                sha256=controls._digest(list(range(matches))),
                ns=[5, 6, 8] * len(b["probes"]),
                median_x2_ns=12,
            )
            if b["variant"] == "generic":
                b.update(generic_plans=8, custom_plans=0)
            blocks.append(b)
    return {
        "seed": 37,
        "blocks": blocks,
        "rewritten": 1000,
        "pg_visibility": False,
        "visibility": {state: {"pages": 7, "all_visible": None} for state in controls.STATES},
        "indexes": [
            {"design": d, "sql": sql, "build_ns": 10, "main_bytes": 100}
            for d, sql in controls._indexes()
        ],
    }


class ControlTests(unittest.TestCase):
    def test_exact_median(self):
        self.assertEqual(controls._median_x2([28001, 28003]), 56004)
        self.assertEqual(controls._median_x2([28002, 28002]), 56004)

    def test_coverage(self):
        data = fixture()
        controls._validate(data, TRACES, 37, False, 100000)
        blocks = data["blocks"]
        for study in ("brand", "warranty", "projection", "connector", "page"):
            self.assertEqual(
                {b["design"] for b in blocks if b["study"] == study}, set(model.DESIGNS)
            )
        self.assertEqual(sum(b["study"] == "coverage" for b in blocks), 12)
        self.assertEqual(sum(b["design"] == "directed" for b in blocks), 2)
        self.assertEqual(
            len({(b["study"], b["design"], b["variant"]) for b in blocks}), len(blocks)
        )

    def test_corruption(self):
        original = fixture()
        for case in (
            "samples",
            "swap",
            "digest",
            "generic",
            "missing",
            "index",
            "median",
            "absence",
            "visibility",
        ):
            with self.subTest(case=case), self.assertRaises(ValueError):
                data = deepcopy(original)
                blocks = data["blocks"]
                match case:
                    case "samples":
                        blocks[0]["ns"].pop()
                    case "swap":
                        first = next(
                            b for b in blocks if b["design"] == "rel" and b["study"] == "brand"
                        )
                        first["plan"] = next(
                            b["plan"]
                            for b in blocks
                            if b["design"] == "flat"
                            and b["study"] == "brand"
                            and b["variant"] == first["variant"]
                        )
                    case "digest":
                        blocks[-1]["sha256"] = "a" * 64
                    case "generic":
                        next(b for b in blocks if b["variant"] == "generic")["custom_plans"] = 1
                    case "missing":
                        blocks.pop()
                    case "index":
                        data["indexes"].pop()
                    case "median":
                        blocks[0]["median_x2_ns"] += 1
                    case "absence":
                        next(b for b in blocks if b["variant"] == "absent")["matches"] = 1
                    case "visibility":
                        data["pg_visibility"] = True
                controls._validate(data, TRACES, 37, False, 100000)
