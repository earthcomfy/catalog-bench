"""Balanced within-workload design transitions and seeded probe schedules."""

import random

import workloads as w
from model import DESIGNS

VERSION = "catalog-crossover-v3"
TRIALS = 8
TASKS = w.READS + w.WRITES


def shuffled(items, seed):
    data = list(items)
    random.Random(seed).shuffle(data)
    return data


def order(items, trial, offset, seed=0):
    """Williams rows for the eight designs. Rotate each phase's workload order."""
    labels = shuffled(items, f"{seed}/labels/{offset}/{items}")
    size = len(labels)
    if items == DESIGNS:
        shift = shuffled(range(size), f"{seed}/rows/{offset}")[trial]
        return tuple(labels[(shift + i) % size] for i in (0, 1, -1, 2, -2, 3, -3, 4))
    return labels[trial % size :] + labels[: trial % size]


def probes(task, trial, size, seed=0):
    """Share each permutation across designs, warm and time in that order."""
    ids = range(1, size + 1)
    if task in w.WRITES or task == "point":
        # Rotate a shuffled permutation across octiles. Never bind a long row to slot 64.
        row = shuffled(ids, f"{seed}/trace/{task}")
        step = shuffled(range(TRIALS), f"{seed}/offsets/{task}")[trial] * size // TRIALS
        return row[step:] + row[:step]
    cycle, slot = divmod(trial, size)
    row = shuffled(ids, f"{seed}/cycle/{task}/{cycle}")
    shift = shuffled(range(size), f"{seed}/shift/{task}/{cycle}")[slot]
    return row[shift:] + row[:shift]


def warm_kind(task):
    if task in w.READS:
        return "same_query"
    return "staged_lookup" if task == "insert" else "point"


def expected(trace, trials, seed):
    for phase in (w.READS, w.WRITES):
        for trial in range(trials):
            for task in order(phase, trial, 0, seed):
                ids = probes(task, trial, len(trace[task]), seed)
                for pos, d in enumerate(order(DESIGNS, trial, TASKS.index(task), seed)):
                    yield {
                        "design": d,
                        "workload": task,
                        "trial": trial + 1,
                        "position": pos + 1,
                        "warm_kind": warm_kind(task),
                        "warm": ids,
                        "timed": ids,
                    }
