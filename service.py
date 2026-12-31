"""Short closed-loop and paced bursts on separate disposable clones. No client imports for offline checks."""

import csv
import gzip
import hashlib
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from threading import Barrier
from time import perf_counter_ns as clock
from time import sleep

import model
import workloads as w

PACED_RATE = 2000
MAINTENANCE = ("vacuum_count", "autovacuum_count", "analyze_count", "autoanalyze_count")
HEADER = [
    "design",
    "client",
    "sequence",
    "operation",
    "id",
    "start_ns",
    "elapsed_ns",
    "rows",
    "target_ns",
    "lag_ns",
    "outcome",
]
OPS = ("point", "five", "update")


def _require(condition, detail):
    if not condition:
        raise ValueError(f"service: {detail}")


def _config(seed, smoke, n, traces, paced=False):
    order = list(model.DESIGNS)
    random.Random(f"service:{seed}").shuffle(order)
    return {
        "order": order,
        "seed": seed,
        "rows": n,
        "mode": "paced" if paced else "closed-loop",
        "short_burst": True,
        "clients": 2 if paced else 4,
        "per_client": 100 if smoke else (2000 if paced else 12000),
        "target_ops_s": PACED_RATE if paced else None,
        "autovacuum": paced,
        "gin_limit_kb": 4096 if paced else 512,
        "gin_limit_artificially_lowered": not paced,
        "brand_param": traces["selective"][0][0],
    }


def _streams(config):
    # Keep full responses immutable for exact validation even under concurrency.
    n, seed = config["rows"], config["seed"]
    keys = random.Random(f"keys:{seed}").sample(range(1, n + 1), min(n // 10, 1024) + 1)
    hot = keys.pop()
    reserved = set(keys)
    streams = []
    for worker in range(config["clients"]):
        rng = random.Random(f"worker:{seed}:{worker}")
        calls = []
        # Every 20 calls contain the exact mix, independently permuted.
        for _ in range(config["per_client"] // 20):
            batch = [("point", rng.choice(keys)) for _ in range(8)]
            batch.extend(("five", rng.randint(1, n - 4)) for _ in range(2))
            batch.extend([("update", hot)] * 5)
            while len(batch) < 20:
                key = rng.randint(1, n)
                if key != hot and key not in reserved:
                    batch.append(("update", key))
            rng.shuffle(batch)
            calls.extend(batch)
        streams.append(calls)
    return streams


def _updates(streams):
    return Counter(i for stream in streams for op, i in stream if op == "update")


def _distribution(values):
    data = sorted(values)
    return {
        "calls": len(data),
        **{f"p{p}_ns": data[(p * len(data) - 1) // 100] for p in (50, 95, 99)},
        "max_ns": data[-1],
    }


def _target(config, client, seq):
    """Fixed arrivals, round-robin across clients. Overdue calls stay queued."""
    rate = config["target_ops_s"]
    if rate is None:
        return None
    return (seq * config["clients"] + client) * 1_000_000_000 // rate


def _summary(events, config):
    # Each window has one quarter of completions, regardless of issuing client.
    ordered = sorted(events, key=lambda x: x[2] + x[3])
    paced = config["target_ops_s"] is not None
    start = 0 if paced else min(x[2] for x in ordered)

    def stats(rows, begin):
        end = sum(rows[-1][2:4])
        extra = {}
        if paced:
            period = _target(config, 0, 1)
            extra.update(
                lag=_distribution(x[6] for x in rows),
                scheduled_to_finish=_distribution(x[6] + x[3] for x in rows),
                late_one_period=sum(x[6] >= period for x in rows),
            )
        return dict(
            **extra,
            elapsed_ns=end - begin,
            ops_s=round(len(rows) * 1e9 / (end - begin), 3),
            **_distribution(x[3] for x in rows),
            by_operation={
                op: _distribution(x[3] for x in rows if x[0] == op)
                for op in OPS
                if any(x[0] == op for x in rows)
            },
        )

    step = len(events) // 4
    intervals = []
    for offset in range(0, len(events), step):
        begin = start if not offset else sum(ordered[offset - 1][2:4])
        intervals.append(stats(ordered[offset : offset + step], begin))
    return dict(**stats(ordered, start), intervals=intervals, errors=0)


def _worker(dsn, d, client, stream, points, barrier, origin, config):
    import psycopg

    sql = {op: w.sql(d, op) for op in ("point", "update")}
    sql["five"] = f"SELECT id FROM {d}.products WHERE id >= %s::bigint ORDER BY id LIMIT 5"
    rows = []
    with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as conn:
        if config["gin_limit_artificially_lowered"]:
            conn.execute(f"SET gin_pending_list_limit = {config['gin_limit_kb']}")
        _require(
            conn.execute(
                "SELECT setting::int FROM pg_settings WHERE name='gin_pending_list_limit'"
            ).fetchone()
            == (config["gin_limit_kb"],),
            "GIN setting",
        )
        barrier.wait(timeout=30)
        for seq, (op, i) in enumerate(stream):
            statement, params = sql[op], (i,)
            target = _target(config, client, seq)
            if target is not None:
                while (remaining := origin[0] + target - clock()) > 0:
                    sleep(remaining / 1e9)
            begin = clock()
            try:
                result = conn.execute(statement, params, prepare=False).fetchall()
                elapsed = clock() - begin
            except Exception as exc:
                raise RuntimeError(
                    (
                        d,
                        client,
                        seq,
                        op,
                        i,
                        target,
                        begin - origin[0],
                        clock() - begin,
                        getattr(exc, "sqlstate", None),
                    )
                ) from exc
            start = begin - origin[0]
            lag = start - target if target is not None else None
            if op == "point":
                expected = [(i, points[i])]
            elif op == "five":
                expected = [(j,) for j in range(i, i + 5)]
            else:
                expected = [(i,)]
            _require(result == expected, (d, client, seq, op, i, target, start, elapsed))
            rows.append((op, i, start, elapsed, len(result), target, lag, "ok"))
        conn.execute("SELECT pg_stat_force_next_flush()")
    return rows


def _snapshot(conn, d, observe):
    result = conn.execute(
        """SELECT n_tup_upd,n_tup_hot_upd,n_tup_newpage_upd,
            pg_total_relation_size(relid),n_dead_tup,
            vacuum_count,autovacuum_count,analyze_count,autoanalyze_count,
            (pg_current_wal_insert_lsn()-'0/0'::pg_lsn)::bigint
            FROM pg_stat_user_tables WHERE schemaname=%s AND relname='products'""",
        (d,),
    ).fetchone()
    stats = dict(
        zip(
            ("updates", "hot", "new_page", "bytes", "dead_tuples", *MAINTENANCE, "wal"),
            result,
            strict=True,
        )
    )
    if observe:
        stats["pending"] = _pending(conn)
    return stats


def _pending(conn):
    return list(
        conn.execute(
            "SELECT pending_pages,pending_tuples FROM pgstatginindex('gin.document_idx')"
        ).fetchone()
    )


def _check_final(conn, d, counts):
    # Verify complete canonical output and exact increments for every written key.
    query = f"""SELECT id, c.doc::text,
        jsonb_set(s.doc,'{{attrs,reviews}}', to_jsonb(
        (s.doc#>>'{{attrs,reviews}}')::int + delta),false)::text
        FROM unnest(%s::bigint[], %s::int[]) AS changes(id,delta)
        JOIN public.source s USING(id) JOIN {d}.canonical c USING(id) ORDER BY id"""
    ids = sorted(counts)
    result = conn.execute(query, (ids, [counts[i] for i in ids])).fetchall()
    _require([r[0] for r in result] == ids, d)
    digest = hashlib.sha256()
    for i, actual, expected in result:
        _require(actual == expected, (d, i))
        digest.update(f"{i}\t{actual}\n".encode())
    return digest.hexdigest()


def _probe(conn, d, param, count):
    sql = w.sql(d, "selective")
    start = clock()
    answer = conn.execute(sql, (param,), prepare=False).fetchall()
    elapsed = clock() - start
    _require(answer == [(count,)], (d, "brand"))
    return {"count": count, "ns": elapsed}


def _exercise(conn, d, streams, points, writer, observe, param, count, config):
    before = _snapshot(conn, d, observe)
    probes = []
    # Barrier action runs once after all connections and session settings are ready.
    origin = []
    barrier = Barrier(len(streams), action=lambda: origin.append(clock()))
    with ThreadPoolExecutor(max_workers=len(streams)) as pool:
        jobs = [
            pool.submit(_worker, conn.info.dsn, d, k, stream, points, barrier, origin, config)
            for k, stream in enumerate(streams)
        ]
        if observe:
            while len(probes) < 10000 and wait(jobs, timeout=0.025).not_done:
                if origin:
                    probes.append([clock() - origin[0], *_pending(conn)])
        groups = [job.result() for job in jobs]
    after = _snapshot(conn, d, observe)
    events = []
    for k, group in enumerate(groups):
        for seq, row in enumerate(group):
            writer.writerow((d, k, seq, *row))
            events.append(row)

    info = {
        "summary": _summary(events, config),
        "before": before,
        "after": after,
        "wal_bytes": after["wal"] - before["wal"],
        "pending_samples": probes,
        "churned": _probe(conn, d, param, count),
    }
    if d == "gin":
        start = clock()
        pages = conn.execute("SELECT gin_clean_pending_list('gin.document_idx')").fetchone()[0]
        info.update(
            clean_ns=clock() - start, clean_pages=pages, cleaned=_probe(conn, d, param, count)
        )
    start = clock()
    conn.execute(f"VACUUM {d}.products")
    vacuum_ns = clock() - start
    conn.execute("SELECT pg_stat_force_next_flush()")
    info.update(
        vacuum_ns=vacuum_ns,
        vacuumed=_probe(conn, d, param, count),
        final=_snapshot(conn, d, observe),
    )
    counts = _updates(streams)
    total = conn.execute(f"SELECT count(*) FROM {d}.products").fetchone()[0]
    _require(total == config["rows"], (d, "rows"))
    info.update(rows=total, checked=len(counts), sha256=_check_final(conn, d, counts))
    return info


def collect(conn, out: Path, traces, seed: int, smoke: bool, *, paced=False):
    n = conn.execute("SELECT max(id) FROM rel.products").fetchone()[0]
    config = _config(seed, smoke, n, traces, paced)
    name = "paced" if paced else "service"
    _require(
        conn.execute("SHOW autovacuum").fetchone() == ("on" if paced else "off",),
        "autovacuum setting",
    )
    streams = _streams(config)
    ids = sorted({i for calls in streams for op, i in calls if op == "point"})
    points = dict(
        conn.execute(
            "SELECT id,doc::text FROM public.source WHERE id=ANY(%s::bigint[])", (ids,)
        ).fetchall()
    )
    param = config["brand_param"]
    count = conn.execute(
        "SELECT count(*) FROM public.source WHERE id<=%s AND doc @> %s::jsonb", (n, param)
    ).fetchone()[0]
    present = conn.execute(
        "SELECT EXISTS(SELECT FROM pg_available_extensions WHERE name='pgstattuple')"
    ).fetchone()[0]
    if present:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pgstattuple")
    designs = {}
    with gzip.open(out / f"{name}.csv.gz", "wt", newline="", compresslevel=3) as f:
        writer = csv.writer(f)
        writer.writerow(HEADER)
        for d in config["order"]:
            designs[d] = _exercise(
                conn, d, streams, points, writer, present and d == "gin", param, count, config
            )
            print(
                f"Short {name} burst {d}: {designs[d]['summary']['elapsed_ns'] / 1e9:.3f}s",
                flush=True,
            )
    data = {"config": config, "pgstattuple": present, "designs": designs}
    (out / f"{name}.json").write_text(
        json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
    return data


def _integer(value, positive=False):
    _require(type(value) is int and value >= int(positive), "integer metric")


def _same(actual, expected, label):
    # JSON comparison is type-sensitive, including booleans vs integers.
    _require(json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True), label)


def _events(reader, d, streams, config):
    events = []
    first, last = [], []
    for k, calls in enumerate(streams):
        end = 0
        for seq, (op, i) in enumerate(calls):
            row = next(reader, None)
            _require(row is not None and len(row) == len(HEADER), "truncated event")
            _require(row[:5] == [d, str(k), str(seq), op, str(i)], "event identity")
            start, ns, size = map(int, row[5:8])
            target = _target(config, k, seq)
            lag = start - target if target is not None else None
            expected = ["", ""] if lag is None else [str(target), str(lag)]
            _require(row[8:10] == expected and (lag is None or lag >= 0), "arrival and lag")
            _require(row[10] == "ok", "call outcome")
            _require(
                start >= end and ns > 0 and size == (5 if op == "five" else 1), "event outcome"
            )
            if not seq:
                first.append(start)
            end = start + ns
            events.append((op, i, start, ns, size, target, lag, "ok"))
        last.append(end)
    _require(max(first) < min(last), "no common client window")
    return events


def _metrics(info, d, counts, config, observe, count):
    n = config["rows"]
    _same(info["rows"], n, "row count")
    _same(info["checked"], len(counts), "checked keys")
    digest = info["sha256"]
    _require(len(digest) == 64 and all(c in "0123456789abcdef" for c in digest), "write digest")
    for stage in ("churned", "vacuumed") + (("cleaned",) if d == "gin" else ()):
        _integer(info[stage]["ns"], True)
        _same(info[stage]["count"], count, "brand count")
    _integer(info["vacuum_ns"], True)
    before, after, final = (info[key] for key in ("before", "after", "final"))
    for sample in (before, after, final):
        for key in ("updates", "hot", "new_page", "wal", "bytes", "dead_tuples", *MAINTENANCE):
            _integer(sample[key], key in ("wal", "bytes"))
        _require(sample["hot"] + sample["new_page"] <= sample["updates"], "update counters")
        _require(("pending" in sample) == observe, "pending observation")
        if observe:
            pages, tuples = sample["pending"]
            _integer(pages)
            _integer(tuples)
    for key in MAINTENANCE:
        _require(before[key] <= after[key] <= final[key], "maintenance counts")
    _require(
        before["vacuum_count"] == after["vacuum_count"] == final["vacuum_count"] - 1,
        "manual VACUUM",
    )
    if not config["autovacuum"]:
        for key in ("autovacuum_count", "autoanalyze_count"):
            _require(before[key] == final[key], "unexpected automatic maintenance")
    delta = {key: after[key] - before[key] for key in ("updates", "hot", "new_page", "wal")}
    _require(delta["updates"] == counts.total(), "committed increments")
    _require(
        delta["hot"] >= 0
        and delta["new_page"] >= 0
        and delta["hot"] + delta["new_page"] <= counts.total(),
        "HOT counters",
    )
    _require(delta["wal"] > 0 and final["wal"] >= after["wal"], "WAL progression")
    _same(info["wal_bytes"], delta["wal"], "WAL delta")
    for key in ("updates", "hot", "new_page"):
        _require(final[key] == after[key], "post-vacuum updates")
    _require(
        isinstance(info["pending_samples"], list) and len(info["pending_samples"]) <= 10000,
        "pending samples",
    )
    previous = 0
    for ns, pages, tuples in info["pending_samples"]:
        for v in (ns, pages, tuples):
            _integer(v)
        _require(observe and ns > previous, "sampling order")
        previous = ns
    if d == "gin":
        _integer(info["clean_ns"], True)
        _integer(info["clean_pages"])
        if observe:
            _require(before["pending"] == final["pending"] == [0, 0], "unclean GIN")
            # Background cleanup may intervene before the explicit operation.
            pages = after["pending"][0]
            _require(
                info["clean_pages"] <= pages
                if config["autovacuum"]
                else info["clean_pages"] == pages,
                "GIN cleanup",
            )


def _validate(folder: Path, meta: dict, paced):
    """Validate identities, client timelines, derived metrics and write evidence."""
    try:
        name = "paced" if paced else "service"
        data = json.loads((folder / f"{name}.json").read_text())
        traces = json.loads((folder / "traces.json").read_text())
        config = _config(meta["trace_seed"], meta["smoke"], meta["rows"], traces, paced)
        _same(data["config"], config, "configuration")
        streams = _streams(config)
        counts = _updates(streams)
        results = data["designs"]
        _require(set(results) == set(model.DESIGNS), "designs")
        _require(type(data["pgstattuple"]) is bool, "pgstattuple availability")
        _require(len({item["sha256"] for item in results.values()}) == 1, "final documents")
        checks = json.loads((folder / "checks.json").read_text())
        count = checks["reads"]["rel"]["selective"][0]
        _integer(count, True)
        _require(count <= meta["rows"], "brand matches")
        with gzip.open(folder / f"{name}.csv.gz", "rt", newline="") as f:
            reader = csv.reader(f, strict=True)
            _require(next(reader, None) == HEADER, "header")
            for d in config["order"]:
                events = _events(reader, d, streams, config)
                _same(results[d]["summary"], _summary(events, config), "latencies")
                _metrics(results[d], d, counts, config, data["pgstattuple"] and d == "gin", count)
            _require(next(reader, None) is None, "extra events")
        return data
    except (OSError, EOFError, csv.Error, KeyError, TypeError, IndexError, ArithmeticError) as exc:
        raise ValueError(f"invalid service evidence: {exc}") from exc


def validate(folder: Path, meta: dict):
    closed = _validate(folder, meta, False)
    _validate(folder, meta, True)
    return closed
