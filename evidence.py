"""Collection identity and immutable input artifacts. No database dependencies."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCES = (
    "run.py",
    "model.py",
    "workloads.py",
    "schedule.py",
    "cluster.py",
    "startup.py",
    "controls.py",
    "service.py",
    "extras.py",
    "storage.sql",
    "requirements.txt",
    "PROTOCOL.md",
    "evidence.py",
    "bench",
    "build-postgres",
)
BASE = (
    "setup.sql",
    "sql.json",
    "settings.json",
    "relations.csv",
    "storage.csv",
    "indexes.csv",
    "traces.json",
    "checks.json",
    "order.json",
    "samples.csv",
    "controls.json",
    "plan-index.json",
    "startup.json",
    "write-cost.csv",
    "build.csv",
    "preflight.json",
    "summary.csv",
    "service.json",
    "service.csv.gz",
    "paced.json",
    "paced.csv.gz",
    "controls-study.json",
    "extras.json",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    return {f: digest(ROOT / f) for f in SOURCES}


def identity(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def plan_name(d, task, probe, control=False):
    key = "-control" if control else "" if probe == 1 else f"-p{probe}"
    return f"plans/{d}-{task}{key}.json"


def plan_specs(statements, controls, traces):
    for d, queries in statements.items():
        for task, sql in queries.items():
            n = len(traces[task]) if task in ("selective", "broad", "nested", "range") else 1
            for probe in range(1, n + 1):
                yield d, task, probe, False, sql
            if task in controls[d]:
                yield d, task, 1, True, controls[d][task]


def binding(run_id, d, task, probe, control, sql, params):
    return {
        "run_id": run_id,
        "design": d,
        "workload": task,
        "probe": probe,
        "control": control,
        "sql": sql,
        "params": params,
    }


def middle(values):
    """Twice the median, in integer nanoseconds."""
    ordered = sorted(values)
    return ordered[(len(ordered) - 1) // 2] + ordered[len(ordered) // 2]


def summary(raw):
    from collections import defaultdict

    cells = defaultdict(lambda: defaultdict(list))
    for row in raw:
        cells[row["design"], row["workload"]][int(row["trial"])].append(int(row["ns"]))
    for (d, t), blocks in sorted(cells.items()):
        times = sorted(x for block in blocks.values() for x in block)
        medians = [middle(block) for block in blocks.values()]
        n = len(times)
        yield {
            "design": d,
            "workload": t,
            "n": n,
            "trials": len(blocks),
            "median_us": middle(times) / 2000,
            "p95_us": times[(95 * n - 1) // 100] / 1000 if n >= 100 else "",
            "trial_min_us": min(medians) / 2000,
            "trial_max_us": max(medians) / 2000,
            "mean_us": sum(times) / (1000 * n),
            "total_us": sum(times) / 1000,
        }
