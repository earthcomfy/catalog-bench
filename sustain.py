"""Background maintenance diagnostic, protocol 1.

Use two stopped-baseline clones per layout in plain, GIN, GIN, plain order.
Generate 50,000 products with seed 48371. Replay the same two closed-loop
client streams in every arm. Use the service mix, default 4 MiB GIN limit,
autovacuum on, launcher nap 1 s and vacuum scale factor 0.05 to allow cycles
in a short experiment. Other core cluster settings apply. No manual vacuum
after loading. Observe product table statistics roughly every 250 ms, plus
GIN pending pages where available. Counters can lag. Each arm warms for
5,000 calls per client, then starts fresh clients for 80,000 calls each on
the same live database. No reset or pause between measured completion
quartiles. Measure execute through fetch. Throughput spans first dispatch
to last completion. WAL deltas include the observer and background work.
Keep all attempts including failures. Do not extend or discard an arm if
no maintenance completes. This tests ongoing writes at reduced scale under
accelerated vacuum scheduling. It does not estimate long-run equilibrium.
"""

import argparse
import csv
import gzip
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from time import perf_counter_ns

import evidence
import model
import service

ORDER = ("plain", "gin", "gin", "plain")
CONFIG = {
    "rows": 50000,
    "seed": 48371,
    "clients": 2,
    "per_client": 85000,
    "target_ops_s": None,
    "gin_limit_kb": 4096,
    "gin_limit_artificially_lowered": False,
}
SETTINGS = {
    "autovacuum": "on",
    "autovacuum_naptime": "1",
    "autovacuum_vacuum_scale_factor": "0.05",
    "gin_pending_list_limit": "4096",
    "server_version_num": "170012",
    "fsync": "on",
    "full_page_writes": "on",
    "synchronous_commit": "on",
}
WARM = 5000


def utc():
    return datetime.now(UTC).isoformat()


def revision():
    return evidence.identity({**evidence.sources(), "sustain.py": evidence.digest(Path(__file__))})


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n")


def windows():
    streams = service._streams(CONFIG)
    return {"warm": [s[:WARM] for s in streams], "measured": [s[WARM:] for s in streams]}


def phase(conn, d, streams, points, writer, arm, name, pending):
    origin = []
    barrier = Barrier(CONFIG["clients"], action=lambda: origin.append(perf_counter_ns()))
    before = service._snapshot(conn, d, pending)
    samples = []
    with ThreadPoolExecutor(max_workers=CONFIG["clients"]) as pool:
        jobs = [
            pool.submit(
                service._worker, conn.info.dsn, d, k, stream, points, barrier, origin, CONFIG
            )
            for k, stream in enumerate(streams)
        ]
        while wait(jobs, timeout=0.25).not_done:
            if origin:
                samples.append(
                    dict(ns=perf_counter_ns() - origin[0], **service._snapshot(conn, d, pending))
                )
        groups = [job.result() for job in jobs]
    after = service._snapshot(conn, d, pending)
    events = []
    for k, group in enumerate(groups):
        for seq, row in enumerate(group):
            writer.writerow((arm, name, d, k, seq, *row))
            events.append(row)
    return {
        "before": before,
        "after": after,
        "samples": samples,
        "summary": service._summary(events, CONFIG),
        "wal_bytes": after["wal"] - before["wal"],
        "autovacuums": after["autovacuum_count"] - before["autovacuum_count"],
    }


def collect(out):
    import cluster
    import run

    out.mkdir(parents=True, exist_ok=False)
    m = {
        "run_id": str(uuid.uuid4()),
        "started": utc(),
        "revision": revision(),
        "config": CONFIG,
        "warm": WARM,
        "order": list(ORDER),
    }
    write(out / "preflight.json", m)
    m["arms"] = []
    try:
        studies = windows()
        streams = service._streams(CONFIG)
        counts = service._updates(streams)
        ids = sorted({i for calls in streams for op, i in calls if op == "point"})
        with (
            cluster.workspace(True) as (root, _),
            gzip.open(out / "calls.csv.gz", "wt", newline="") as f,
        ):
            writer = csv.writer(f)
            writer.writerow(["arm", "phase", *service.HEADER])
            m["postgres"] = cluster.init(root)
            with (root / "base" / "postgresql.conf").open("a") as conf:
                conf.write("\nautovacuum_naptime='1s'\nautovacuum_vacuum_scale_factor=0.05\n")
            n = CONFIG["rows"]
            with cluster.server(root) as c:
                for d, sql in model._steps(n, CONFIG["seed"], 0):
                    if d in ("source", *ORDER):
                        c.execute(sql)
                m["pgstattuple"] = c.execute(
                    "SELECT EXISTS(SELECT FROM pg_available_extensions WHERE name='pgstattuple')"
                ).fetchone()[0]
                if m["pgstattuple"]:
                    c.execute("CREATE EXTENSION pgstattuple")
                m["catalog"] = run.fingerprint(c, "source", n)
                for d in set(ORDER):
                    service._same(run.fingerprint(c, d + ".canonical", n), m["catalog"], "catalog")
                points = dict(
                    c.execute(
                        "SELECT id,doc::text FROM public.source WHERE id=ANY(%s::bigint[])", (ids,)
                    ).fetchall()
                )
                c.execute("CHECKPOINT")
            for arm, d in enumerate(ORDER, 1):
                with cluster.server(root, True, autovacuum=True) as c:
                    settings = dict(
                        c.execute(
                            "SELECT name,setting FROM pg_settings WHERE name=ANY(%s)",
                            (list(SETTINGS),),
                        ).fetchall()
                    )
                    service._same(settings, SETTINGS, "settings")
                    result = {"design": d, "settings": settings}
                    m["arms"].append(result)
                    for name, requests in studies.items():
                        print(utc(), arm, d, name, flush=True)
                        result[name] = phase(
                            c,
                            d,
                            requests,
                            points,
                            writer,
                            arm,
                            name,
                            d == "gin" and m["pgstattuple"],
                        )
                        print(result[name]["autovacuums"], "background vacuums", flush=True)
                    result["sha256"] = service._check_final(c, d, counts)
                    result["checked"] = len(counts)
                    result["rows"] = c.execute(f"SELECT count(*) FROM {d}.products").fetchone()[0]
                    write(out / "progress.json", m)
        service._same(revision(), m["revision"], "collection sources")
        m.update(finished=utc(), calls_sha256=evidence.digest(out / "calls.csv.gz"))
        m["seal"] = evidence.identity(m)
        write(out / "manifest.json", m)
        (out / "progress.json").unlink()
    except BaseException as e:
        m.update(failed=utc(), error=type(e).__name__, detail=str(e)[:500])
        write(out / "failure.json", m)
        raise


def validate(folder):
    m = json.loads((folder / "manifest.json").read_text())
    same = service._same
    require = service._require
    seal = m.pop("seal")
    same(evidence.identity(m), seal, "seal")
    pre = json.loads((folder / "preflight.json").read_text())
    same(
        pre,
        {
            "run_id": m["run_id"],
            "started": m["started"],
            "revision": revision(),
            "config": CONFIG,
            "warm": WARM,
            "order": list(ORDER),
        },
        "preflight",
    )
    same({k: m[k] for k in pre}, pre, "configuration")
    same(m["calls_sha256"], evidence.digest(folder / "calls.csv.gz"), "calls")
    require(
        uuid.UUID(m["run_id"]).version == 4
        and m["finished"] > m["started"]
        and re.fullmatch("[0-9a-f]{64}", m["catalog"]),
        "identity",
    )
    studies = windows()
    counts = service._updates(service._streams(CONFIG))
    with gzip.open(folder / "calls.csv.gz", "rt", newline="") as f:
        reader = csv.reader(f, strict=True)
        same(next(reader), ["arm", "phase", *service.HEADER], "header")
        for arm, (d, result) in enumerate(zip(ORDER, m["arms"], strict=True), 1):
            same(result["settings"], SETTINGS, "settings")
            same(result["design"], d, "arm")
            same(result["rows"], CONFIG["rows"], "rows")
            same(result["checked"], len(counts), "checked")
            require(
                re.fullmatch("[0-9a-f]{64}", result["sha256"])
                and result["sha256"] == m["arms"][0]["sha256"],
                "contents",
            )
            updates = 0
            for name, streams in studies.items():

                def rows(arm=arm, name=name, streams=streams):
                    for _ in range(sum(map(len, streams))):
                        r = next(reader, None)
                        require(r and r[:2] == [str(arm), name], "window")
                        yield r[2:]

                events = service._events(rows(), d, streams, CONFIG)
                info = result[name]
                same(info["summary"], service._summary(events, CONFIG), "intervals")
                before, after = info["before"], info["after"]
                same(before["updates"], updates, "initial updates")
                updates += service._updates(streams).total()
                same(after["updates"], updates, "updates")
                same(
                    info["autovacuums"],
                    after["autovacuum_count"] - before["autovacuum_count"],
                    "vacuum",
                )
                same(info["wal_bytes"], after["wal"] - before["wal"], "WAL")
                previous = before
                for snap in [*info["samples"], after]:
                    for key in (
                        "autovacuum_count",
                        "autoanalyze_count",
                        "wal",
                        "updates",
                        "hot",
                        "new_page",
                    ):
                        require(snap[key] >= previous[key] >= 0, "counter")
                    require(
                        snap["vacuum_count"] == before["vacuum_count"]
                        and snap["bytes"] > 0
                        and snap["dead_tuples"] >= 0,
                        "maintenance",
                    )
                    if snap is not after:
                        require(snap["ns"] > previous.get("ns", 0), "observer time")
                    if d == "gin" and m["pgstattuple"]:
                        require(len(snap["pending"]) == 2 and min(snap["pending"]) >= 0, "pending")
                    previous = snap
        require(next(reader, None) is None, "extra calls")
    return m


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("run", "verify"))
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    if args.mode == "run":
        collect(args.directory)
    data = validate(args.directory)
    print("Verified", data["run_id"])
