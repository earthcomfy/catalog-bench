"""Verify benchmark results offline without starting PostgreSQL."""

import argparse
import csv
import json
from collections import defaultdict
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path
from statistics import median

import model
import schedule
import workloads as w


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def validate_schedule(ledger, trace, trials, raw):
    blocks = list(schedule.expected(trace, trials))
    require(ledger["blocks"] == blocks, "warmup or timed order mismatch")
    discarded = [
        {"design": d, "workload": t, "probes": list(range(1, len(trace[t]) + 1))}
        for t in w.WRITES
        for d in model.DESIGNS
    ]
    require(ledger["discarded_writes"] == discarded, "discarded warmups mismatch")
    cursor = 0
    for b in blocks:
        task = b["workload"]
        for j, probe in enumerate(b["timed"], 1):
            require(cursor < len(raw), "incomplete observations")
            r = raw[cursor]
            require(
                (
                    r["design"],
                    r["workload"],
                    int(r["trial"]),
                    int(r["position"]),
                    int(r["seq"]),
                    int(r["probe"]),
                )
                == (b["design"], task, b["trial"], b["position"], j, probe),
                "sample identity mismatch",
            )
            cursor += 1
    require(cursor == len(raw), "extra observations")


def validate(folder):
    m = read(folder / "manifest.json")
    require(m["protocol"] == schedule.VERSION, "protocol version")
    smoke = m["smoke"]
    n, trials = (10000, 2) if smoke else (1000000, 5)
    require(
        (n, trials, 48371) == (m["rows"], m["trials"], m["seed"]), "unexpected run configuration"
    )
    require("17.12" in m["postgres"], "PostgreSQL version mismatch")
    designs = set(model.DESIGNS)
    cfg = read(folder / "settings.json")
    for key in ["synchronous_commit", "fsync", "full_page_writes"]:
        require(cfg[key] == "on", f"{key} disabled")
    require(
        cfg["autovacuum"] == "off" and cfg["max_parallel_workers_per_gather"] == "0", "settings"
    )
    checks = read(folder / "checks.json")
    require(set(checks["canonical"]) == designs | {"source"}, "missing digests")
    require(set(checks["canonical"].values()) == {m["checksums"]["catalog"]}, "digest mismatch")
    require(
        sum(checks["subtypes"].values()) == n
        and checks["subtypes"] == m["distribution"]["categories"],
        "subtypes",
    )
    require(digest(folder / "traces.json") == m["checksums"]["traces"], "trace digest")
    trace = read(folder / "traces.json")
    tasks = set(w.READS + w.WRITES)
    require(set(trace) == tasks, "missing trace")
    for task in tasks:
        sizes = (10, 100) if task in (*w.WRITES, "point") else (2, 4 if task == "broad" else 5)
        require(len(set(map(tuple, trace[task]))) == len(trace[task]), "duplicate parameter")
        require(len(trace[task]) == sizes[int(not smoke)], f"trace length {task}")
    require(set(checks["reads"]) == designs, "missing read checks")
    for d in designs:
        require(checks["reads"][d] == checks["reads"]["rel"], f"read mismatch {d}")
        for task in w.READS:
            counts = checks["reads"][d][task]
            require(len(counts) == len(trace[task]) and min(counts) > 0, "missing counts")
    for task in w.WRITES:
        for i in range(1, trials + 1):
            batch = checks["writes"][f"{task}-{i}"]
            require(set(batch) == designs, "missing write checks")
            for doc in batch.values():
                require(
                    doc["checked"] == len(trace[task])
                    and doc == checks["writes"][f"{task}-1"]["rel"],
                    "write mismatch",
                )
    storage = rows(folder / "storage.csv")
    require(len(storage) == 5 and {r["design"] for r in storage} == designs, "storage coverage")
    for row in storage:
        parts = [r for r in rows(folder / "relations.csv") if r["design"] == row["design"]]
        for k in ("heap", "toast", "indexes", "total"):
            require(int(row[k]) == sum(int(r[k]) for r in parts), "inconsistent storage")
        require(
            int(row["total"]) == sum(int(row[k]) for k in ("heap", "toast", "indexes")),
            "total bytes",
        )
    queries = read(folder / "sql.json")
    controls = {
        d: {task: sql for task in tasks if (sql := w.control_sql(d, task))} for d in designs
    }
    require(read(folder / "controls.json") == controls, "control SQL mismatch")
    require(
        (folder / "setup.sql").read_text() == model.setup_sql(n, m["seed"], 128),
        "setup SQL mismatch",
    )
    for d in designs:
        for task in tasks:
            require(queries[d][task] == w.sql(d, task), "SQL mismatch")
            plans = ("", "-control") if task in controls[d] else ("",)
            for suffix in plans:
                plan = read(folder / f"plans/{d}-{task}{suffix}.json")[0]["Plan"]
                require(
                    "Actual Rows" in plan and "Shared Hit Blocks" in plan, "plan missing metrics"
                )
    raw = rows(folder / "samples.csv")
    samples, positions = defaultdict(dict), defaultdict(set)
    for row in raw:
        d, t = row["design"], row["workload"]
        i, pos, j = (int(row[k]) for k in ("trial", "position", "seq"))
        val = float(row["us"])
        require(
            d in designs and t in tasks and 1 <= i <= trials and 1 <= pos <= 5, "unexpected block"
        )
        block = samples[d, t, i]
        require(j == len(block) + 1 and isfinite(val) and val > 0, "invalid observation")
        block[j] = val
        positions[d, t, i].add(pos)
    require(digest(folder / "order.json") == m["checksums"]["order"], "order digest")
    validate_schedule(read(folder / "order.json"), trace, trials, raw)
    summary = rows(folder / "summary.csv")
    require(len(summary) == 40, "summary length")
    mids = {}
    for row in summary:
        d, t = row["design"], row["workload"]
        blocks = [samples[d, t, i] for i in range(1, trials + 1)]
        places = [positions[d, t, i] for i in range(1, trials + 1)]
        require(all(len(b) == len(trace[t]) for b in blocks), "incomplete block")
        require(
            all(len(x) == 1 for x in places) and len(set.union(*places)) == trials,
            "unbalanced order",
        )
        values = sorted(x for b in blocks for x in b.values())
        trial_medians = [median(b.values()) for b in blocks]
        mids[d, t] = median(values)
        require(int(row["n"]) == len(values) and int(row["trials"]) == trials, "sample size")
        require(float(row["median_us"]) == mids[d, t], "median")
        require(
            float(row["trial_min_us"]) == min(trial_medians)
            and float(row["trial_max_us"]) == max(trial_medians),
            "spread",
        )
        require(
            (float(row["p95_us"]) == values[ceil(0.95 * len(values)) - 1])
            if len(values) >= 100
            else row["p95_us"] == "",
            "p95",
        )
    require(len(mids) == 40, "missing cell")
    print(
        f"{folder} verified. {n:,} products, {len(raw):,} samples, catalog {m['checksums']['catalog']}"
    )
    return mids


def compare(first, second, output=None):
    a, b = validate(first), validate(second)
    for f in ("setup.sql", "sql.json", "traces.json", "checks.json", "controls.json", "order.json"):
        require(digest(first / f) == digest(second / f), f"replication differs in {f}")
    changes = [(d, t, a[d, t], b[d, t], 100 * (b[d, t] / a[d, t] - 1)) for d, t in sorted(a)]
    print(f"Median absolute change {median(abs(r[-1]) for r in changes):.2f}%")
    print("Largest absolute change", max(changes, key=lambda r: abs(r[-1])))
    if output:
        with output.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["design", "workload", "first_us", "repeat_us", "change_pct"])
            writer.writerows(changes)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("first", type=Path)
    cli.add_argument("second", type=Path, nargs="?")
    cli.add_argument("--csv", type=Path)
    args = cli.parse_args()
    if args.second:
        compare(args.first, args.second, args.csv)
    else:
        validate(args.first)
