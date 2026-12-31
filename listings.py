"""Exploratory ordered-page and maintained-document experiment, protocol 1.

Use three independent full builds, seed pairs (48371,48371) twice and
(92717,82717) once. Run one build at a time. Core database settings and
seeded requests apply. Preserve the sealed catalog experiments separately.
Freeze the runner before building. Keep failures. Do not retry individual
requests. Smoke uses reduced traces, orders and repetitions only for checks.

Measure all eight alternatives on matching inputs. Primary contrasts are
GIN containment vs GIN plus ordered expression lookup, ordered expression
with and without GIN, typed brand vs (brand,id) vs (brand,id) including
listing fields, and flat reconstruction vs synchronous trigger maintenance.
Compare full response, ordered page and write medians, trial dispersion,
space, build time and WAL. Do not infer steady state or universal winners.
Use the same JSON filter parameter, same 20-row cap and identical output.
Page probes cover the five core brands plus brand 1. Keep head and tail
separate. Record per-probe replays. Counts and checks run outside timing.

Run eight balanced trials per workload, using the core warmup and timing
rules. Retain all returned values for checks after each block.
Writes use a fresh stopped-baseline clone per workload and trial.
The cached layout maintains an additional JSONB copy on every insert or
update, including initial load. Independently validate the typed columns
and document. Measure costs with the trigger active.

Finally ANALYZE the unchanged mixed table twelve times at target 200.
Within each statistics sample, cross predicate (containment or scalar) and
planning (custom or generic) in shuffled order. Reuse prepared statements
within each arm. Warm and time a full cycle, plus separately replay each
probe using EXPLAIN ANALYZE, including absent brand 4097. Repeat containment
on the original GIN-only table with custom plans as a reference. Report
the interior histogram brand hits and GIN count replays after each cycle.
Treat plan counts as descriptions of these replays only. ANALYZE uses its own
random samples. No claim that a replay identifies a timed call's plan.
"""

import argparse
import gzip
import hashlib
import json
import random
import uuid
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from time import perf_counter_ns

import evidence
import model
import schedule
import workloads as w

BASE = {
    "plain": "plain",
    "gin": "gin",
    "mixed": "gin",
    "ordered": "plain",
    "flat": "flat",
    "cached": "flat",
    "typed": "flat",
    "cover": "flat",
}
TASKS = ("point", "page", *w.WRITES)
ARMS = (
    ("gin", "containment", "custom"),
    ("mixed", "containment", "custom"),
    ("mixed", "scalar", "custom"),
    ("mixed", "containment", "generic"),
    ("mixed", "scalar", "generic"),
)
FULL_SEEDS = ((48371, 48371), (48371, 48371), (92717, 82717))
VERSION = "listing-1"


def now():
    return datetime.now(UTC).isoformat()


def revision():
    return evidence.identity({**evidence.sources(), "listings.py": evidence.digest(Path(__file__))})


def setup(d, n):
    base = BASE[d]
    for stmt in model._ddl(base):
        yield stmt.replace(base, d, 1)
    if d == "cached":
        expr = model._canonical("flat").split(" AS SELECT id, ", 1)[1].split(" AS doc FROM", 1)[0]
        yield "ALTER TABLE cached.products ADD COLUMN response jsonb NOT NULL"
        yield f"""CREATE FUNCTION cached.rebuild() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            SELECT {expr} INTO NEW.response FROM (SELECT (NEW).*) products;
            RETURN NEW;
        END $$"""
        yield """CREATE TRIGGER maintain BEFORE INSERT OR UPDATE ON cached.products
            FOR EACH ROW EXECUTE FUNCTION cached.rebuild()"""
        yield (
            model._canonical(base)
            .replace("flat.", "cached.")
            .replace("cached.canonical", "cached.reconstructed")
        )
        yield "CREATE VIEW cached.canonical AS SELECT id,response AS doc FROM cached.products"
    else:
        yield model._canonical(base).replace(base + ".", d + ".")
    yield model._root_select(base, f"public.source WHERE id <= {n} ORDER BY id").replace(
        base + ".", d + "."
    )
    for stmt in model._indexes(base):
        if d in ("typed", "cover") and "INDEX brand_idx " in stmt:
            suffix = " INCLUDE (title,price)" if d == "cover" else ""
            yield f"CREATE INDEX ordered_idx ON {d}.products (brand,id){suffix}"
        else:
            yield stmt.replace(base + ".", d + ".")
    if d in ("mixed", "ordered"):
        yield f"CREATE INDEX ordered_idx ON {d}.products (((doc->>'brand')::integer),id)"
    yield f"VACUUM (ANALYZE) {d}.products"


def query(d, task, predicate=None):
    base = BASE[d]
    if task != "page":
        return w.sql(base, task).replace(base + ".", d + ".")
    select = w.projection_sql(base).split(" FROM ", 1)[0]
    if predicate is None:
        predicate = "containment" if d in ("plain", "gin") else "scalar"
    facet = "plain" if predicate == "containment" else ("flat" if base == "flat" else "expr")
    return (
        select
        + " "
        + w._filter(facet, "selective").replace(facet + ".", d + ".")
        + " ORDER BY id LIMIT 20"
    )


def requests(traces):
    return {
        t: traces[t] if t != "page" else [*traces["selective"], [json.dumps({"brand": 1})]]
        for t in TASKS
    }


def orders(seed, trials, trace):
    for phase in (TASKS[:2], w.WRITES):
        for trial in range(trials):
            for task in schedule.order(phase, trial, 0, seed):
                labels = schedule.order(model.DESIGNS, trial, TASKS.index(task), seed)
                names = dict(zip(model.DESIGNS, BASE, strict=True))
                for pos, k in enumerate(labels, 1):
                    yield (
                        task,
                        trial + 1,
                        pos,
                        names[k],
                        schedule.probes(task, trial, len(trace[task]), seed),
                    )


def digest(rows):
    return evidence.identity([list(x) for x in rows])


def references(c, trace, n):
    ref = {}
    for task in TASKS:
        ref[task] = []
        for params in trace[task]:
            if task == "page":
                filters = "FROM public.source WHERE id<=" + str(n) + " AND doc @> %s::jsonb"
                rows = c.execute(
                    "SELECT id,doc->>'title',(doc->>'price')::integer "
                    + filters
                    + " ORDER BY id LIMIT 20",
                    params,
                ).fetchall()
                count = c.execute("SELECT count(*) " + filters, params).fetchone()[0]
                if len(rows) != min(count, 20):
                    raise ValueError("page size")
                ref[task].append({"count": count, "rows": rows})
            else:
                i = params[0]
                doc = c.execute(
                    "SELECT doc::text FROM public.source WHERE id=%s", params
                ).fetchone()[0]
                if task in ("update", "large_update"):
                    obj = json.loads(doc)
                    obj["attrs"]["reviews"] += 1
                    doc = c.execute("SELECT %s::jsonb::text", (json.dumps(obj),)).fetchone()[0]
                ref[task].append([(i, doc)])
    return ref


def explain(c, sql, p):
    return c.execute(
        "EXPLAIN (ANALYZE,VERBOSE,BUFFERS,WAL,TIMING OFF,FORMAT JSON) " + sql, p, prepare=False
    ).fetchone()[0][0]


def measure(c, d, task, trial, pos, ids, trace, ref):
    import gc

    import run

    sql = query(d, task)
    write = task in w.WRITES
    cold = run.snapshot(c, d) if write else None
    warm = (
        ("SELECT doc FROM public.source WHERE id=%s" if task == "insert" else query(d, "point"))
        if write
        else sql
    )
    batch = [trace[task][i - 1] for i in ids]
    answers = []
    ns = []
    gaps = []
    gc.collect()
    gc.disable()
    try:
        for p in batch:
            c.execute(warm, p, prepare=False).fetchall()
        last = perf_counter_ns()
        for p in batch:
            start = perf_counter_ns()
            answer = c.execute(sql, p, prepare=False).fetchall()
            end = perf_counter_ns()
            gaps.append(start - last)
            ns.append(end - start)
            answers.append(answer)
            last = end
    finally:
        gc.enable()
    record = {
        "design": d,
        "task": task,
        "trial": trial,
        "position": pos,
        "probes": ids,
        "ns": ns,
        "gap_ns": gaps,
    }
    expected = ref[task]
    if write:
        delta = [int(y - x) for x, y in zip(cold, run.snapshot(c, d), strict=True)]
        record["counters"] = dict(
            zip(("wal_bytes", "inserted", "updated", "hot", "new_page"), delta, strict=True)
        )
        if answers != [[(p[0],)] for p in batch]:
            raise ValueError("write keys")
        for view in ["canonical", "reconstructed"] if d == "cached" else ["canonical"]:
            observed = c.execute(
                f"SELECT id,doc::text FROM {d}.{view} WHERE id=ANY(%s::bigint[]) ORDER BY id",
                ([p[0] for p in batch],),
            ).fetchall()
            if observed != sorted(row[0] for row in expected):
                raise ValueError("write contents")
        record["sha256"] = digest(observed)
        by_id = dict(observed)
        record["proofs"] = [digest([(i, by_id[i])]) for (i,) in trace[task]]
        record["canonical_digest"] = hashlib.sha256(
            "".join(f"{i}\t{doc}\n" for i, doc in observed).encode()
        ).hexdigest()
    else:
        if task == "page":
            expected = [item["rows"] for item in expected]
        if answers != [expected[i - 1] for i in ids]:
            raise ValueError("read contents")
        record["sha256"] = evidence.identity(answers)
        keyed = dict(zip(ids, answers, strict=True))
        record["proofs"] = [digest(keyed[i]) for i in sorted(keyed)]
    return record


def resampling(seed, smoke):
    rng = random.Random(f"resample-{seed}")
    for i in range(2 if smoke else 12):
        arms = list(ARMS)
        rng.shuffle(arms)
        yield i + 1, arms


def sensitivity(c, trace, ref, seed, smoke):
    data = []
    probes = [*trace["page"], [json.dumps({"brand": 4097})]]
    expected = [b["rows"] for b in ref["page"]] + [[]]
    for iteration, arms in resampling(seed, smoke):
        timings = {}
        for d in ("gin", "mixed"):
            start = perf_counter_ns()
            c.execute(f"ANALYZE {d}.products")
            timings[d] = perf_counter_ns() - start
        histograms = {d: histogram(c, d, probes) for d in timings}
        blocks = []
        for d, kind, mode in arms:
            sql = query(d, "page", kind)
            c.execute(f"SET plan_cache_mode = force_{mode}_plan")
            c.execute("PREPARE listing(jsonb) AS " + sql.replace("%s", "$1"))
            calls = ["EXECUTE listing('" + p[0] + "'::jsonb)" for p in probes]
            for stmt in calls:
                c.execute(stmt, prepare=False).fetchall()
            ns = []
            for stmt, target in zip(calls, expected, strict=True):
                start = perf_counter_ns()
                rows = c.execute(stmt, prepare=False).fetchall()
                ns.append(perf_counter_ns() - start)
                if rows != target:
                    raise ValueError("prepared page")
            plans = [explain(c, stmt, None) for stmt in calls]
            generic, custom = c.execute(
                "SELECT generic_plans,custom_plans FROM pg_prepared_statements WHERE name='listing'"
            ).fetchone()
            c.execute("DEALLOCATE listing")
            blocks.append(
                {
                    "design": d,
                    "predicate": kind,
                    "mode": mode,
                    "sql": sql,
                    "ns": ns,
                    "plans": plans,
                    "custom": custom,
                    "generic": generic,
                    "sha256": evidence.identity(expected),
                }
            )
        c.execute("RESET plan_cache_mode")
        data.append(
            {
                "iteration": iteration,
                "analyze_ns": timings,
                "histograms": histograms,
                "count_plans": [explain(c, w.sql("gin", "selective"), p) for p in probes],
                "blocks": blocks,
            }
        )
    return data


def histogram(c, d, probes):
    # Keep bucket brands, excluding payload text. Endpoints remain explicit.
    row = c.execute(
        """SELECT null_frac,n_distinct,most_common_freqs,
        (SELECT array_agg((doc->>'brand')::int ORDER BY pos)
        FROM unnest(histogram_bounds::text::jsonb[]) WITH ORDINALITY AS x(doc,pos))
        FROM pg_stats WHERE schemaname=%s AND tablename='products' AND attname='doc'""",
        (d,),
    ).fetchone()
    brands = row[3] or []
    return {
        "null_frac": row[0],
        "distinct": row[1],
        "mcv_freqs": row[2],
        "brands": brands,
        "interior": [brands[1:-1].count(json.loads(p[0])["brand"]) for p in probes],
    }


def collect(out, slot, smoke):
    import cluster
    import run

    out.mkdir(parents=True, exist_ok=False)
    n, trials = (10000, 2) if smoke else (1000000, 8)
    seed, trace_seed = FULL_SEEDS[slot - 1]
    frozen = {
        "protocol": VERSION,
        "revision": revision(),
        "run_id": str(uuid.uuid4()),
        "started": now(),
        "slot": slot,
        "seed": seed,
        "trace_seed": trace_seed,
        "smoke": smoke,
        "rows": n,
        "trials": trials,
    }
    run.write(out / "preflight.json", frozen)
    m = dict(
        **frozen,
        platform=run.platform.platform(),
        python=run.platform.python_version(),
        psycopg=run.psycopg.__version__,
        hardware=run.hardware(),
        blocks=[],
        plans={},
        storage={},
        load=run.load(),
    )
    try:
        with cluster.workspace(smoke) as (root, _free):
            m["postgres"] = cluster.init(root)
            with cluster.server(root) as c:
                m["settings"] = dict(
                    c.execute(
                        "SELECT name,setting FROM pg_settings WHERE name NOT IN ('data_directory','config_file','hba_file','ident_file','unix_socket_directories','application_name','session_authorization','role')"
                    ).fetchall()
                )
                print(now(), "source")
                for stage, stmt in model._steps(n, seed, 128):
                    if stage != "source":
                        break
                    c.execute(stmt)
                m["catalog"] = run.fingerprint(c, "source", n)
                tr = w.traces(c, n, trace_seed, smoke)
                trace = requests(tr)
                m["traces"] = tr
                ref = references(c, trace, n)
                m["pages"] = ref["page"]
                m["point_sha256"] = [
                    hashlib.sha256(rows[0][1].encode()).hexdigest() for rows in ref["point"]
                ]
                m["proofs"] = {t: [digest(rows) for rows in ref[t]] for t in TASKS if t != "page"}
                m["sql"] = {d: {t: query(d, t) for t in TASKS} for d in BASE}
                for d in BASE:
                    print(now(), "build", d)
                    build = []
                    for stmt in setup(d, n):
                        start = perf_counter_ns()
                        c.execute(stmt)
                        build.append([stmt, perf_counter_ns() - start])
                    total = c.execute(f"SELECT pg_total_relation_size('{d}.products')").fetchone()[
                        0
                    ]
                    indexes = c.execute(
                        """SELECT indexrelname,pg_relation_size(indexrelid),pg_get_indexdef(indexrelid)
                    FROM pg_stat_user_indexes WHERE schemaname=%s ORDER BY 1""",
                        (d,),
                    ).fetchall()
                    m["storage"][d] = {"total": total, "indexes": indexes, "build": build}
                for d in BASE:
                    print(now(), "check", d)
                    for view in ["canonical", "reconstructed"] if d == "cached" else ["canonical"]:
                        if run.fingerprint(c, d + "." + view, n) != m["catalog"]:
                            raise ValueError(f"{d}.{view}")
                c.execute("CHECKPOINT")
                blocks = list(orders(trace_seed, trials, trace))
                for task, i, pos, d, ids in blocks:
                    if task in w.WRITES:
                        break
                    if pos == 1:
                        print(now(), task, i)
                    m["blocks"].append(measure(c, d, task, i, pos, ids, trace, ref))
            with cluster.server(root, True) as c:
                for t in w.WRITES:
                    for d in BASE:
                        for p in trace[t]:
                            if c.execute(query(d, t), p, prepare=False).fetchall() != [(p[0],)]:
                                raise ValueError("discarded write")
            for t, group in groupby((b for b in blocks if b[0] in w.WRITES), key=lambda b: b[:2]):
                print(now(), *t)
                with cluster.server(root, True) as c:
                    for task, i, pos, d, ids in group:
                        m["blocks"].append(measure(c, d, task, i, pos, ids, trace, ref))
            with cluster.server(root, True) as c:
                for d in BASE:
                    m["plans"][d] = {
                        t: [
                            explain(c, query(d, t), p)
                            for p in (trace[t] if t == "page" else trace[t][:1])
                        ]
                        for t in ("page", "point")
                    }
                print(now(), "statistics samples")
                m["resampling"] = sensitivity(c, trace, ref, trace_seed, smoke)
        if revision() != frozen["revision"]:
            raise ValueError("source changed")
        m.update(finished=now(), end_load=run.load())
        m["seal"] = evidence.identity(m)
        with gzip.open(out / "evidence.json.gz", "wt") as f:
            json.dump(m, f, sort_keys=True, allow_nan=False)
        print(now(), "complete", m["run_id"])
    except BaseException as e:
        run.write(
            out / "failure.json",
            dict(
                **frozen,
                failed=now(),
                error=type(e).__name__,
                reason=str(e)[:500],
                completed_blocks=len(m["blocks"]),
            ),
        )
        raise


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("full", "smoke"))
    cli.add_argument("out", type=Path)
    cli.add_argument("slot", type=int, choices=(1, 2, 3))
    args = cli.parse_args()
    collect(args.out, args.slot, args.mode == "smoke")
