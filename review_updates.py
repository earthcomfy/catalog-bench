"""Matched review increments, exploratory protocol 1. Freeze before collection.

One disposable 17.12 server with core settings, one autocommit client. Use
4,096 seeded products. Replace only descriptions by 96 or 5,120 byte prefixes
of the same per-ID hex string. Cross hybrid/hot, both lengths, fillfactor
80/100 and presence/absence of the category + warranty expression index.
Build fresh logged tables in ascending ID order, then secondary indexes and
VACUUM ANALYZE. Shuffle 16 arms once and reverse for repetition two. Use
seed 48371 for catalog and independent ID and arm permutations. Increment
the first 256 shuffled IDs once each in identical order in all 32 blocks.

Check all documents before and after each block. Warm each full point
lookup once in trace order. Disable cyclic GC across warmup and timing.
No prepared statements. Time execute through fetched RETURNING id, including
commit, with perf_counter_ns. Block time includes client checks. Retain all
samples and report per-block median and nearest-rank p95. No retries. Stop
and record failures. No explicit checkpoint between loading and updating.
WAL is the cluster insert-position delta, including background activity.

Compare matched block medians, WAL, HOT and heap page moves, TOAST chunk
turnover and storage. Use the warranty toggle to test index dependence of
HOT, fillfactor to vary page space and length to vary external storage.
Length can also change row density and check costs. These short first-pass
writes cannot isolate CPU costs or estimate sustained write performance.
"""

import argparse
import gc
import json
import random
import uuid
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from time import perf_counter_ns

import evidence
import extras
import model
import workloads

SEED, N, COUNT = 48371, 4096, 256
FILE = "review_updates.json"
SETTINGS = {
    "server_version_num": "170012",
    "block_size": "8192",
    "autovacuum": "off",
    "fsync": "on",
    "synchronous_commit": "on",
    "full_page_writes": "on",
    "wal_level": "replica",
    "track_counts": "on",
    "plan_cache_mode": "force_custom_plan",
    "jit": "off",
}


def schedule():
    ids = list(range(1, N + 1))
    random.Random(SEED).shuffle(ids)
    arms = list(product(("hybrid", "hot"), extras.LENGTHS.values(), (80, 100), (False, True)))
    random.Random(SEED).shuffle(arms)
    order = [
        {"trial": t, "position": p, "design": d, "length": n, "fillfactor": f, "warranty": w}
        for t, block in enumerate((arms, reversed(arms)), 1)
        for p, (d, n, f, w) in enumerate(block, 1)
    ]
    return ids[:COUNT], order


def setup(arm):
    d = arm["design"]
    schema, ddl = model._ddl(d)
    yield schema
    yield f"{ddl} WITH (fillfactor={arm['fillfactor']})"
    yield model._root_select(d, f"stage_{arm['length']} ORDER BY id")
    yield model._canonical(d)
    for sql in model._indexes(d):
        if arm["warranty"] or "INDEX warranty_idx " not in sql:
            yield sql
    yield f"VACUUM (ANALYZE) {d}.products"


def protocol():
    ids, order = schedule()
    return {
        "protocol": __doc__,
        "seed": SEED,
        "rows": N,
        "ids": ids,
        "order": order,
        "sources": {**evidence.sources(), "review_updates.py": evidence.digest(Path(__file__))},
        "sql": {
            d: {k: workloads.sql(d, k) for k in ("point", "update")} for d in ("hybrid", "hot")
        },
    }


def stage(c):
    for group, stmt in model._steps(N, SEED, 0):
        if group != "source":
            break
        c.execute(stmt)
    descriptions = [extras._description(i, "long") for i in range(1, N + 1)]
    c.execute(
        """CREATE TEMP TABLE descriptions AS SELECT id, txt
        FROM unnest(%s::text[]) WITH ORDINALITY AS x(txt,id)""",
        (descriptions,),
    )
    for length in extras.LENGTHS.values():
        c.execute(f"""CREATE TEMP TABLE stage_{length} AS SELECT id,
            jsonb_set(doc,'{{attrs,description}}',to_jsonb(left(txt,{length})),false) doc
            FROM public.source JOIN descriptions USING(id)""")
        if c.execute(f"""SELECT count(*) FROM stage_{length}
            WHERE octet_length(doc#>>'{{attrs,description}}')={length}""").fetchone() != (N,):
            raise ValueError("Invalid description lengths")


def inspect_table(c, arm, ids, changed):
    d = arm["design"]
    expected = """CASE WHEN s.id=ANY(%s::bigint[]) THEN
        jsonb_set(s.doc,'{attrs,reviews}',to_jsonb((s.doc#>>'{attrs,reviews}')::integer+1),false)
        ELSE s.doc END"""
    checked, errors = c.execute(
        f"""SELECT count(*), count(*) FILTER (
        WHERE a.doc IS DISTINCT FROM {expected}) FROM {d}.canonical a
        FULL JOIN stage_{arm["length"]} s USING(id)""",
        (ids if changed else [],),
    ).fetchone()
    if checked != N or errors:
        raise ValueError("Full catalog mismatch")
    pages = dict(
        c.execute(
            f"""SELECT id,(ctid::text::point)[0]::integer
        FROM {d}.products WHERE id=ANY(%s::bigint[])""",
            (ids,),
        ).fetchall()
    )
    sizes = c.execute(f"""SELECT pg_relation_size(oid),pg_total_relation_size(reltoastrelid),
        pg_indexes_size(oid),pg_total_relation_size(oid)
        FROM pg_class WHERE oid='{d}.products'::regclass""").fetchone()
    return {
        "checked": checked,
        "pages": [pages[i] for i in ids],
        "heap_bytes": sizes[0],
        "toast_bytes": sizes[1],
        "index_bytes": sizes[2],
        "total_bytes": sizes[3],
    }


def counters(c, d):
    from run import snapshot

    base = snapshot(c, d)
    toast = c.execute(f"""SELECT n_tup_ins,n_tup_del FROM pg_stat_all_tables
        WHERE relid=(SELECT reltoastrelid FROM pg_class WHERE oid='{d}.products'::regclass)""").fetchone()
    return [int(x) for x in (*base, *toast)]


def metrics(row):
    ns = row["ns"]
    fields = (*extras.COUNTERS, "toast_inserted", "toast_deleted")
    return dict(
        zip(fields, (y - x for x, y in zip(row["start"], row["end"], strict=True)), strict=True),
        median_us=evidence.middle(ns) / 2000,
        p95_us=sorted(ns)[(95 * COUNT - 1) // 100] / 1000,
    )


def collect(c, row, ids, sql):
    d = row["design"]
    for stmt in setup(row):
        c.execute(stmt)
    row["before"] = inspect_table(c, row, ids, False)
    gc.collect()
    gc.disable()
    try:
        for i in ids:
            result = c.execute(sql["point"], (i,), prepare=False).fetchall()
            if len(result) != 1 or result[0][0] != i:
                raise ValueError("Invalid warmup")
        row["start"] = counters(c, d)
        expected = [(i,) for i in ids]
        begin = perf_counter_ns()
        row["ns"] = extras._cycle(c, sql["update"], ids, expected)
        row["elapsed_ns"] = perf_counter_ns() - begin
        row["end"] = counters(c, d)
    finally:
        gc.enable()
    row.update(metrics(row))
    row["after"] = inspect_table(c, row, ids, True)
    c.execute(f"DROP SCHEMA {d} CASCADE")


def check(row, spec, block_size):
    keys = {
        "start",
        "end",
        "before",
        "after",
        "ns",
        "elapsed_ns",
        *extras.COUNTERS,
        "toast_inserted",
        "toast_deleted",
        "median_us",
        "p95_us",
    }
    if set(row) != keys | set(spec) or evidence.identity(
        {k: row[k] for k in spec}
    ) != evidence.identity(spec):
        raise ValueError("Unexpected arm")
    if (
        not extras._positive(row["ns"], COUNT)
        or type(row["elapsed_ns"]) is not int
        or row["elapsed_ns"] < sum(row["ns"])
    ):
        raise ValueError("Invalid timing")
    for key in ("start", "end"):
        if len(row[key]) != 7 or any(type(x) is not int or x < 0 for x in row[key]):
            raise ValueError("Invalid counter snapshot")
    calculated = metrics(row)
    if (
        evidence.identity(calculated) != evidence.identity({k: row[k] for k in calculated})
        or row["wal_bytes"] <= 0
        or row["inserted"] != 0
        or row["updated"] != COUNT
        or min(row[k] for k in ("hot_updated", "new_page", "toast_inserted", "toast_deleted")) < 0
        or row["hot_updated"] + row["new_page"] > COUNT
    ):
        raise ValueError("Inconsistent block summary")
    for phase in ("before", "after"):
        s = row[phase]
        sizes = [s[k] for k in ("heap_bytes", "toast_bytes", "index_bytes", "total_bytes")]
        if (
            s["checked"] != N
            or not extras._positive(sizes, 4)
            or sum(sizes[:3]) > sizes[3]
            or any(x % block_size for x in sizes)
            or len(s["pages"]) != COUNT
            or any(type(p) is not int or not 0 <= p < sizes[0] // block_size for p in s["pages"])
        ):
            raise ValueError("Invalid size or physical page")
    moves = sum(x != y for x, y in zip(row["before"]["pages"], row["after"]["pages"], strict=True))
    if moves != row["new_page"]:
        raise ValueError("Heap page changes disagree with server counters")


def validate(folder):
    folder = Path(folder)
    pre = json.loads((folder / "preflight.json").read_text())
    data = json.loads((folder / FILE).read_text())
    expected = protocol()
    if (folder / "failure.json").exists() or evidence.identity(pre) != evidence.identity(
        dict(expected, run_id=str(uuid.UUID(data["run_id"])), started=data["started"])
    ):
        raise ValueError("Failed run or preflight mismatch")
    if (
        data["seal"] != evidence.identity({k: v for k, v in data.items() if k != "seal"})
        or data["preflight"] != evidence.identity(pre)
        or data["ids"] != pre["ids"]
        or not SETTINGS.items() <= data["settings"].items()
        or datetime.fromisoformat(data["ended"]) <= datetime.fromisoformat(data["started"])
    ):
        raise ValueError("Run identity, settings or timing mismatch")
    for row, spec in zip(data["arms"], pre["order"], strict=True):
        check(row, spec, int(data["settings"]["block_size"]))
    return data


def write(path, data):
    path.write_text(json.dumps(data, sort_keys=True, allow_nan=False) + "\n")


def run(folder):
    import cluster
    from run import hardware

    folder.mkdir(parents=True, exist_ok=False)
    pre = dict(protocol(), run_id=str(uuid.uuid4()), started=datetime.now(UTC).isoformat())
    write(folder / "preflight.json", pre)
    data = {
        "run_id": pre["run_id"],
        "started": pre["started"],
        "preflight": evidence.identity(pre),
        "ids": pre["ids"],
        "arms": [],
    }
    try:
        data["hardware"] = hardware()
        with cluster.workspace(True) as (root, _):
            data["postgres"] = cluster.init(root)
            with cluster.server(root) as c:
                data["settings"] = dict(
                    c.execute("""SELECT name,setting FROM pg_settings
                    WHERE name NOT IN ('data_directory','config_file','hba_file','ident_file',
                    'unix_socket_directories','application_name','session_authorization','role')""").fetchall()
                )
                if not SETTINGS.items() <= data["settings"].items():
                    raise ValueError("Unexpected settings")
                stage(c)
                for spec in pre["order"]:
                    row = spec.copy()
                    data["arms"].append(row)
                    collect(c, row, pre["ids"], pre["sql"][row["design"]])
                    check(row, spec, int(data["settings"]["block_size"]))
        data["ended"] = datetime.now(UTC).isoformat()
        data["seal"] = evidence.identity(data)
        write(folder / FILE, data)
        validate(folder)
    except BaseException as exc:
        write(folder / "failure.json", dict(data, error=repr(exc)))
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "verify"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "run":
        run(args.folder)
    result = validate(args.folder)
    print(result["run_id"], len(result["arms"]), "verified blocks")
