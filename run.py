"""Run the catalog benchmark with a single PostgreSQL client."""

import csv
import gc
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg

import cluster
import model
import schedule
import workloads as w

SEED, EXTRA = 48371, 128


def utc():
    return datetime.now(UTC).isoformat()


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n")


def table(path, fields, rows):
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(fields.split())
        writer.writerows(rows)


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def hardware():
    if sys.platform == "darwin":
        return {
            "cpu": command("sysctl", "-n", "machdep.cpu.brand_string"),
            "memory": int(command("sysctl", "-n", "hw.memsize")),
            "os_version": command("sw_vers", "-productVersion"),
        }
    cpu = next(
        (
            x.split(":")[-1].strip()
            for x in Path("/proc/cpuinfo").read_text().splitlines()
            if x.startswith("model name")
        ),
        platform.machine(),
    )
    return {"cpu": cpu, "memory": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")}


def load(detail=False):
    data = {"at": utc(), "load": os.getloadavg()}
    if detail and sys.platform == "darwin":
        data["swap"] = command("sysctl", "-n", "vm.swapusage")
        top = command("top", "-l", "2", "-s", "1", "-n", "0")
        data["cpu"] = [s for s in top.splitlines() if s.startswith("CPU usage")][-1:]
    return data


def storage(c, out):
    rows = c.execute(Path("storage.sql").read_text(), (list(model.DESIGNS),)).fetchall()
    for d, name, heap, toast, indexes, total in rows:
        if heap + toast + indexes != total:
            raise ValueError(f"storage mismatch {d}.{name}")
    table(out / "relations.csv", "design relation heap toast indexes total", rows)
    sums = [
        (d, *(sum(r[i] for r in rows if r[0] == d) for i in range(2, 6))) for d in model.DESIGNS
    ]
    if any(r[-1] <= 0 for r in sums):
        raise ValueError("Missing storage")
    table(out / "storage.csv", "design heap toast indexes total", sums)
    details = c.execute(
        """SELECT schemaname,relname,indexrelname,pg_relation_size(indexrelid),
        pg_get_indexdef(indexrelid) FROM pg_stat_user_indexes
        WHERE schemaname=ANY(%s) ORDER BY 1,2,3""",
        (list(model.DESIGNS),),
    ).fetchall()
    table(out / "indexes.csv", "design relation index main_bytes definition", details)


def fingerprint(c, relation, n):
    digest = hashlib.sha256()
    count = 0
    with c.cursor().copy(
        f"COPY (SELECT id, doc FROM {relation} WHERE id <= {n} ORDER BY id) TO STDOUT"
    ) as copy:
        for record in copy:
            digest.update(record)
            count += 1
    if count != n or (
        relation != "source" and c.execute(f"SELECT count(*) FROM {relation}").fetchone()[0] != n
    ):
        raise ValueError(f"Count mismatch for {relation}")
    return digest.hexdigest()


def subtypes(c, expected):
    counts = {
        name: c.execute(f"SELECT count(*) FROM rel.{name}").fetchone()[0] for name in model.SUBTYPES
    }
    if sum(counts.values()) != expected:
        raise ValueError(f"Unexpected subtype count {counts}")
    return counts


def describe(c, n):
    quant = "percentile_disc(ARRAY[0.5,0.9,0.95,0.99,1]) within group(order by bytes)"
    return c.execute(f"""SELECT jsonb_build_object('categories',
        (SELECT jsonb_object_agg(category,qty) FROM (SELECT doc->>'category' category,
        count(*) qty FROM source WHERE id<={n} GROUP BY 1) x),
        'text_bytes_p50_p90_p95_p99_max',{quant}, 'mean_text_bytes',round(avg(bytes),2),
        'note_missing',count(*) FILTER(WHERE note IS NULL),
        'note_null',count(*) FILTER(WHERE note='null'::jsonb),
        'large_count',count(*) FILTER(WHERE id%64=0))
        FROM (SELECT id,octet_length(doc::text) bytes,doc#>'{{attrs,note}}' note
              FROM source WHERE id<={n}) x""").fetchone()[0]


def operation(c, statement, params):
    return c.execute(statement, params, prepare=False).fetchall()


def block(c, writer, statements, d, task, trial, pos, trace, expected, ledger):
    statement = statements[d][task]
    write_task = task in w.WRITES
    ids = schedule.probes(task, trial, len(trace))
    record = {
        "design": d,
        "workload": task,
        "trial": trial + 1,
        "position": pos + 1,
        "warm_kind": schedule.warm_kind(task),
        "warm": [],
        "timed": [],
    }
    lookup = statement
    if write_task:
        lookup = (
            "SELECT doc FROM source WHERE id=%s" if task == "insert" else statements[d]["point"]
        )
    for probe in ids:
        params = trace[probe - 1]
        warmed = operation(c, lookup, params)
        if len(warmed) != 1:
            raise ValueError(f"Missing warmup result for {task} {probe}")
        if task in w.READS and task != "point" and warmed != [(expected[d][task][probe - 1],)]:
            raise ValueError(f"Warmup count mismatch for {task} {probe}")
        record["warm"].append(probe)
    gc.collect()
    gc.disable()
    try:
        samples = []
        for i, probe in enumerate(ids):
            p = trace[probe - 1]
            t0 = time.perf_counter_ns()
            result = operation(c, statement, p)
            ns = time.perf_counter_ns() - t0
            if write_task and result != [(p[0],)]:
                raise ValueError((task, d, p, result))
            if task == "point" and (len(result) != 1 or result[0][0] != p[0]):
                raise ValueError((task, d, p))
            if not write_task and task != "point" and result != [(expected[d][task][probe - 1],)]:
                raise ValueError((task, d, p, result))
            record["timed"].append(probe)
            samples.append((d, task, trial + 1, pos + 1, i + 1, probe, ns / 1000))
    finally:
        gc.enable()
    writer.writerows(samples)
    ledger["blocks"].append(record)


def explain(c, out, statements, traces):
    plans = out / "plans"
    plans.mkdir()
    controls = {}
    prefix = "EXPLAIN (ANALYZE, BUFFERS, WAL, FORMAT JSON) "
    for d in model.DESIGNS:
        controls[d] = {}
        for task, statement in statements[d].items():
            alt = w.control_sql(d, task)
            if alt:
                controls[d][task] = alt
            for suffix, sql in [("", statement), ("-control", alt)]:
                if sql:
                    plan = c.execute(prefix + sql, traces[task][0]).fetchone()[0]
                    write(plans / f"{d}-{task}{suffix}.json", plan)
    write(out / "controls.json", controls)


def execute(smoke, out):
    n, trials = (10000, 2) if smoke else (1000000, 5)
    out.mkdir(parents=True, exist_ok=False)
    ledger = {"blocks": [], "discarded_writes": []}
    m = dict(
        protocol=schedule.VERSION,
        rows=n,
        trials=trials,
        seed=SEED,
        extra=EXTRA,
        smoke=smoke,
        started=utc(),
        python=platform.python_version(),
        psycopg=psycopg.__version__,
        platform=platform.platform(),
        logical_cpu=os.cpu_count(),
        **hardware(),
        before=load(True),
        blocks=[],
        checksums={},
    )
    statements = {d: {k: w.sql(d, k) for k in (*w.READS, *w.WRITES)} for d in model.DESIGNS}
    write(out / "sql.json", statements)
    (out / "setup.sql").write_text(model.setup_sql(n, SEED, EXTRA))
    checks = {"canonical": {}, "writes": {}}
    with cluster.workspace(smoke) as (root, free), (out / "samples.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["design", "workload", "trial", "position", "seq", "probe", "us"])
        m.update(postgres=cluster.init(root), disk_free_bytes=free)
        with cluster.server(root) as c:
            write(
                out / "settings.json",
                dict(
                    c.execute(
                        "SELECT name,setting FROM pg_settings WHERE name NOT IN ('data_directory','config_file','hba_file','ident_file','unix_socket_directories','application_name','session_authorization','role')"
                    ).fetchall()
                ),
            )
            m["version"] = c.execute("SELECT version()").fetchone()[0]
            print(utc(), "build", n)
            model.build(c, n, SEED, EXTRA)
            storage(c, out)
            m["distribution"] = describe(c, n)
            checks["subtypes"] = subtypes(c, n)
            if checks["subtypes"] != m["distribution"]["categories"]:
                raise ValueError("Subtype counts differ from source")
            for d in ("source", *model.DESIGNS):
                print(utc(), "digest", d)
                checks["canonical"][d] = fingerprint(
                    c, "source" if d == "source" else d + ".canonical", n
                )
            if len(set(checks["canonical"].values())) != 1:
                raise ValueError(checks["canonical"])
            traces = w.traces(c, n, SEED, smoke)
            write(out / "traces.json", traces)
            m["checksums"].update(
                catalog=checks["canonical"]["source"],
                traces=hashlib.sha256((out / "traces.json").read_bytes()).hexdigest(),
            )
            print(utc(), "verify reads")
            checks["reads"] = w.verify_reads(c, model.DESIGNS, traces)
            write(out / "checks.json", checks)
            c.execute("CHECKPOINT")
            m["pre_timing"] = load(True)

            for trial in range(trials):
                for task in schedule.order(w.READS, trial, 0):
                    m["blocks"].append(dict(trial=trial + 1, workload=task, **load()))
                    for pos, d in enumerate(
                        schedule.order(model.DESIGNS, trial, w.READS.index(task))
                    ):
                        block(
                            c,
                            writer,
                            statements,
                            d,
                            task,
                            trial,
                            pos,
                            traces[task],
                            checks["reads"],
                            ledger,
                        )
                    f.flush()
            m["after_reads"] = load(True)
        with cluster.server(root, True) as c:
            for task in w.WRITES:
                for d in model.DESIGNS:
                    ids = []
                    for probe, p in enumerate(traces[task], 1):
                        if operation(c, statements[d][task], p) != [(p[0],)]:
                            raise ValueError("Write warmup failed")
                        ids.append(probe)
                    ledger["discarded_writes"].append(
                        {"design": d, "workload": task, "probes": ids}
                    )
        for trial in range(trials):
            for task in schedule.order(w.WRITES, trial, 0):
                with cluster.server(root, True) as c:
                    m["blocks"].append(dict(trial=trial + 1, workload=task, **load()))
                    for pos, d in enumerate(
                        schedule.order(model.DESIGNS, trial, w.WRITES.index(task))
                    ):
                        block(
                            c, writer, statements, d, task, trial, pos, traces[task], None, ledger
                        )
                    f.flush()
                    if task == "insert":
                        subtypes(c, n + len(traces[task]))
                    checks["writes"][f"{task}-{trial + 1}"] = {
                        d: w.verify_writes(c, d, task, traces[task]) for d in model.DESIGNS
                    }
        m["post_timing"] = load(True)
        print(utc(), "capture plans")
        with cluster.server(root, True) as c:
            explain(c, out, statements, traces)
    write(out / "order.json", ledger)
    m["checksums"]["order"] = hashlib.sha256((out / "order.json").read_bytes()).hexdigest()
    m["finished"] = utc()
    write(out / "checks.json", checks)
    write(out / "manifest.json", m)
    print(utc(), "done", out)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("full", "smoke"):
        raise SystemExit("use ./bench full|smoke [destination]")
    execute(sys.argv[1] == "smoke", Path(sys.argv[2]))
