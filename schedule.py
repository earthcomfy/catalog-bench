"""Rotate design order and replay the same one-based probe IDs for warmup and timing."""

import workloads as w
from model import DESIGNS

VERSION = "equal-lag-v2"
FIVE = ((1, 2, 3, 4, 5), (4, 5, 2, 3, 1), (3, 1, 5, 2, 4), (2, 4, 1, 5, 3), (5, 3, 4, 1, 2))
FOUR = ((1, 2, 4, 3), (3, 4, 2, 1), (4, 1, 3, 2), (2, 3, 1, 4), (4, 3, 1, 2))
TWO = ((1, 2), (2, 1))


def order(items, trial, offset):
    shift = (trial + offset) % len(items)
    return items[shift:] + items[:shift]


def probes(task, trial, size):
    if task in w.WRITES or task == "point":
        return tuple(range(1, size + 1))
    return {2: TWO, 4: FOUR, 5: FIVE}[size][trial]


def warm_kind(task):
    if task in w.READS:
        return "same_query"
    return "staged_lookup" if task == "insert" else "point"


def expected(trace, trials):
    for phase in (w.READS, w.WRITES):
        for trial in range(trials):
            for task in order(phase, trial, 0):
                ids = list(probes(task, trial, len(trace[task])))
                for pos, d in enumerate(order(DESIGNS, trial, phase.index(task))):
                    yield {
                        "design": d,
                        "workload": task,
                        "trial": trial + 1,
                        "position": pos + 1,
                        "warm_kind": warm_kind(task),
                        "warm": ids,
                        "timed": ids,
                    }
