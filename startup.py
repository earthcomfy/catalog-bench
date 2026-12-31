"""Randomized, within-clone pause diagnostics apart from the main measurements."""

import gc
import json
from time import perf_counter_ns, sleep

import schedule
import workloads as w

ARMS = ("before", "between", "idle")
LAYOUTS = ("plain", "gin", "rel", "hybrid", "generated")


def groups(seed, smoke):
    for task in ("selective", "point"):
        for i in range(2 if smoke else 6):
            for d in schedule.shuffled(LAYOUTS, f"{seed}/start/{i}/{task}"):
                # Balance each pause arm's position twice across six repetitions.
                arms = schedule.shuffled(ARMS, f"{seed}/{task}/{d}/{i // 3}")
                for a in range(3):
                    yield task, i, d, arms[(a + i) % 3]


def collect(c, out, traces, seed, smoke, counts):
    data = []
    for task, i, d, arm in groups(seed, smoke):
        sql = w.sql(d, task)
        trace = traces[task]
        probes = schedule.probes(task, i, len(trace), seed)
        if task == "point":
            probes = probes[:10]
        # Precompute all parameters to avoid setup inside the gaps.
        batch = [trace[p - 1] for p in probes]
        rows = []
        if arm != "between":
            gc.collect()
        gc.disable()
        try:
            for p in batch:
                c.execute(sql, p, prepare=False).fetchall()
            last = perf_counter_ns()
            if arm == "between":
                gc.collect()
            elif arm == "idle":
                sleep(0.003)
            for cycle in range(2):
                for probe, p in zip(probes, batch, strict=True):
                    start = perf_counter_ns()
                    result = c.execute(sql, p, prepare=False).fetchall()
                    end = perf_counter_ns()
                    if len(result) != 1 or result[0][0] != (
                        p[0] if task == "point" else counts[d][task][probe - 1]
                    ):
                        raise ValueError("startup result")
                    rows.append([cycle + 1, probe, start - last, end - start])
                    last = end
        finally:
            gc.enable()
        data.append({"task": task, "trial": i + 1, "design": d, "arm": arm, "events": rows})
    (out / "startup.json").write_text(json.dumps(data, separators=(",", ":")) + "\n")


def validate(folder, meta, trace):
    data = json.loads((folder / "startup.json").read_text())
    seed = meta["trace_seed"]
    for row, (task, i, d, arm) in zip(data, groups(seed, meta["smoke"]), strict=True):
        if (row["task"], row["trial"], row["design"], row["arm"]) != (task, i + 1, d, arm):
            raise ValueError("startup condition")
        ids = schedule.probes(task, i, len(trace[task]), seed)[:10]
        expected = [(k, p) for k in (1, 2) for p in ids]
        for (cycle, p, gap, ns), key in zip(row["events"], expected, strict=True):
            if (cycle, p) != key or not (
                type(gap) is int and gap >= 0 and type(ns) is int and ns > 0
            ):
                raise ValueError("startup sample")
