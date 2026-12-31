"""Offline diagnostic design, oracle and corruption checks."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import extras
import model
import workloads as w

TRACES = {"update": [[i] for i in range(1, 11)], "insert": [[10001 + i] for i in range(10)]}


def fixture():
    data = extras._schedule(TRACES, 37, True)
    for study, name in data["order"]:
        arm = data[study][name]
        insert = study == "length"
        digest = {"long": "a", "short": "b"}.get(arm["variant"], "c" if study == "stock" else "d")
        arm.update(
            ns=[11] * 10,
            elapsed_ns=120,
            wal_bytes=9026,
            inserted=10 if insert else 0,
            updated=0 if insert else 10,
            hot_updated=0,
            new_page=0 if insert else 2,
            sha256=digest * 64,
        )
        if study in ("brand", "fillfactor"):
            arm["total_bytes"] = 262144
        if study == "brand":
            arm.update(
                brands=list(range(1, 11)),
                matches=[23] * 10,
                point_ns=[10] * 10,
                count_ns=[7] * 10,
                index_bytes=32768,
            )
    return data


class DiagnosticTests(unittest.TestCase):
    def test_schedule(self):
        data = fixture()
        self.assertEqual(len(data["order"]), 18)
        self.assertEqual(set(data["stock"]), set(model.DESIGNS))
        for design, arm in data["stock"].items():
            self.assertEqual(arm["sql"], w.stock_sql(design))
            self.assertEqual(sorted(arm["ids"]), list(range(1, 11)))
        ids = data["brand"]["expr"]["ids"]
        self.assertTrue(all(i <= 1024 and i % 64 for i in ids))
        for arm in [*data["brand"].values(), *data["fillfactor"].values()]:
            self.assertEqual(arm["ids"], ids)
        for arm in data["length"].values():
            self.assertEqual(arm["ids"], data["length"]["gin_long"]["ids"])
        self.assertEqual(len(extras._description(7, "long")), 5120)
        self.assertEqual(extras._description(7, "long")[:96], extras._description(7, "short"))

    def test_subset_ddl(self):
        data = fixture()
        for study in ("brand", "fillfactor"):
            for arm in data[study].values():
                conn = Mock()
                conn.execute.return_value.rowcount = 1024
                conn.execute.return_value.fetchone.return_value = (32768,)
                extras._setup(conn, study, arm, 1024)
                sql = " ".join(call.args[0] for call in conn.execute.call_args_list)
                self.assertIn("VACUUM (ANALYZE)", sql)
                if study == "brand":
                    self.assertIn("INCLUDING ALL EXCLUDING INDEXES, PRIMARY KEY (id)", sql)
                    self.assertEqual(sql.count("CREATE INDEX brand_idx"), 1)
                else:
                    self.assertIn("INCLUDING ALL) WITH (fillfactor=" + arm["variant"] + ")", sql)

    def test_exact_oracle(self):
        original = {1: '{"stock":0,"attrs":{"reviews":0}}'}
        for study, target in (
            ("stock", '{"stock":1,"attrs":{"reviews":0}}'),
            ("brand", '{"stock":0,"attrs":{"reviews":1}}'),
        ):
            self.assertEqual(len(extras._check(study, "", original, {1: target})), 64)
            for invalid in ("true", "1.0", "0"):
                with self.assertRaises(ValueError):
                    extras._check(study, "", original, {1: target.replace("1", invalid)})

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            data = fixture()
            (folder / "traces.json").write_text(json.dumps(TRACES))
            (folder / extras.FILE).write_text(json.dumps(data))
            self.assertEqual(extras.validate(folder, {"trace_seed": 37, "smoke": True}), data)

    def test_corruption(self):
        for case in (
            "arm",
            "order",
            "sql",
            "ids",
            "elapsed",
            "wal",
            "counter",
            "update",
            "hot",
            "digest",
            "match",
            "index",
            "timing",
            "length",
        ):
            with self.subTest(case=case), self.assertRaises(ValueError):
                data = fixture()
                stock = data["stock"]["plain"]
                brand = data["brand"]["expr"]
                match case:
                    case "arm":
                        data["fillfactor"].pop("hot_80")
                    case "order":
                        data["order"].reverse()
                    case "sql":
                        stock["sql"] = w.stock_sql("gin")
                    case "ids":
                        data["length"]["gin_short"]["ids"].reverse()
                    case "elapsed":
                        stock["elapsed_ns"] = 109
                    case "wal":
                        stock["wal_bytes"] = 0
                    case "counter":
                        stock["new_page"] = False
                    case "update":
                        stock["updated"] = 9
                    case "hot":
                        stock["hot_updated"] = 9
                    case "digest":
                        brand["sha256"] = "f" * 64
                    case "match":
                        brand["matches"][0] += 1
                    case "index":
                        brand["index_bytes"] = brand["total_bytes"]
                    case "timing":
                        brand["count_ns"].pop()
                    case "length":
                        for arm in data["length"].values():
                            arm["sha256"] = "e" * 64
                extras._validate(data, TRACES, 37, True)
