"""Run the catalog benchmark with a single PostgreSQL client."""

import argparse
import csv
import gc
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg

import cluster
import controls
import evidence
import extras
import model
import schedule
import service
import startup
import workloads as w

EXTRA = 128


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


def block(c, writer, statements, d, task, trial, pos, trace, checks, ledger, m):
    statement = statements[d][task]
    write_task = task in w.WRITES
    ids = schedule.probes(task, trial, len(trace), m["trace_seed"])
    batch = [(p, trace[p - 1]) for p in ids]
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
    samples = []
    texts = []
    m["active"] = {"design": d, "workload": task, "trial": trial + 1, "position": pos + 1}
    gc.collect()
    gc.disable()
    try:
        for probe, p in batch:
            warmed = operation(c, lookup, p)
            if len(warmed) != 1:
                raise ValueError(f"Missing warmup result for {task} {probe}")
            if (
                not write_task
                and task != "point"
                and warmed != [(checks["reads"][d][task][probe - 1],)]
            ):
                raise ValueError(f"Warmup count mismatch for {task} {probe}")
            record["warm"].append(probe)
        last = time.perf_counter_ns()
        for i, (probe, p) in enumerate(batch, 1):
            t0 = time.perf_counter_ns()
            result = operation(c, statement, p)
            end = time.perf_counter_ns()
            if task == "point":
                if len(result) != 1 or result[0][0] != p[0]:
                    raise ValueError((task, d, p))
                texts.append((probe, result[0][1]))
            else:
                expected = p[0] if write_task else checks["reads"][d][task][probe - 1]
                if result != [(expected,)]:
                    raise ValueError((task, d, p, result))
            record["timed"].append(probe)
            samples.append((d, task, trial + 1, pos + 1, i, probe, end - t0, t0 - last))
            last = end
            del result
    except Exception:
        m["active"].update(completed=len(samples), probe=probe)
        raise
    finally:
        gc.enable()
    for probe, doc in texts:
        if hashlib.sha256(doc.encode()).hexdigest() != checks["proofs"]["source"][task][probe - 1]:
            raise ValueError("timed point mismatch")
    writer.writerows(samples)
    ledger["blocks"].append(record)
    m.pop("active")


def explain(c, out, statements, traces, run_id):
    """Collect diagnostic plans independently of sample clocks. Never persist plan writes."""
    (out / "plans").mkdir()
    alts = {d: {t: q for t in schedule.TASKS if (q := w.control_sql(d, t))} for d in model.DESIGNS}
    write(out / "controls.json", alts)
    prefix = "EXPLAIN (ANALYZE, VERBOSE, BUFFERS, WAL, FORMAT JSON) "
    index = {}
    for d, t, p, control, sql in evidence.plan_specs(statements, alts, traces):
        params = traces[t][p - 1]
        name = evidence.plan_name(d, t, p, control)
        with c.transaction(force_rollback=True):
            plan = c.execute(prefix + sql, params, prepare=False).fetchone()[0]
        write(out / name, plan)
        index[name] = dict(
            **evidence.binding(run_id, d, t, p, control, sql, params),
            sha256=evidence.digest(out / name),
        )
    write(out / "plan-index.json", index)


def snapshot(c, d):
    c.execute("SELECT pg_stat_force_next_flush()")
    c.execute("SELECT pg_stat_clear_snapshot()")
    return c.execute(
        """SELECT pg_current_wal_insert_lsn()-'0/0'::pg_lsn,
        n_tup_ins,n_tup_upd,n_tup_hot_upd,n_tup_newpage_upd
        FROM pg_stat_user_tables WHERE schemaname=%s AND relname='products'""",
        (d,),
    ).fetchone()


def build(c, n, seed, out):
    log = []
    for i, (stage, stmt) in enumerate(model._steps(n, seed, EXTRA), 1):
        if not log or log[-1][1] != stage:
            print(utc(), "loading", stage)
        start = time.perf_counter_ns()
        c.execute(stmt)
        log.append((i, stage, stmt.split()[0], time.perf_counter_ns() - start))
    table(out / "build.csv", "step design command ns", log)


def measure(out, m):
    smoke, n, trials = m["smoke"], m["rows"], m["trials"]
    seed, trace_seed = m["seed"], m["trace_seed"]
    statements = {d: {k: w.sql(d, k) for k in schedule.TASKS} for d in model.DESIGNS}
    write(out / "sql.json", statements)
    (out / "setup.sql").write_text(model.setup_sql(n, seed, EXTRA))
    checks = {"canonical": {}, "writes": {}, "proofs": {}}
    ledger = {"blocks": [], "discarded_writes": []}
    costs = []
    with cluster.workspace(smoke) as (root, free), (out / "samples.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["design", "workload", "trial", "position", "seq", "probe", "ns", "gap_ns"])
        m.update(postgres=cluster.init(root), disk_free_bytes=free)
        m["phase"] = "load"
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
            m["locale"] = c.execute(
                "SELECT datcollate,datctype FROM pg_database WHERE datname=current_database()"
            ).fetchone()
            build(c, n, seed, out)
            storage(c, out)
            m["distribution"] = describe(c, n)
            checks["subtypes"] = subtypes(c, n)
            if checks["subtypes"] != m["distribution"]["categories"]:
                raise ValueError("Subtype counts differ from source")
            m["phase"] = "equivalence"
            for d in ("source", *model.DESIGNS):
                print(utc(), "digest", d)
                checks["canonical"][d] = fingerprint(
                    c, "source" if d == "source" else d + ".canonical", n
                )
            if len(set(checks["canonical"].values())) != 1:
                raise ValueError(checks["canonical"])
            traces = w.traces(c, n, trace_seed, smoke)
            write(out / "traces.json", traces)
            m["checksums"].update(
                catalog=checks["canonical"]["source"], traces=evidence.digest(out / "traces.json")
            )
            print(utc(), "verify reads")
            checks["reads"] = w.verify_reads(c, model.DESIGNS, traces, checks["proofs"])
            c.execute("CHECKPOINT")
            m["pre_timing"] = load(True)
            m["phase"] = "read"
            for trial in range(trials):
                print(utc(), "reads", trial + 1)
                for task in schedule.order(w.READS, trial, 0, trace_seed):
                    m["blocks"].append(dict(trial=trial + 1, workload=task, **load()))
                    for pos, d in enumerate(
                        schedule.order(model.DESIGNS, trial, schedule.TASKS.index(task), trace_seed)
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
                            checks,
                            ledger,
                            m,
                        )
                    f.flush()
            m["after_reads"] = load(True)
        m["phase"] = "write"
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
            print(utc(), "writes", trial + 1)
            for task in schedule.order(w.WRITES, trial, 0, trace_seed):
                with cluster.server(root, True) as c:
                    m["blocks"].append(dict(trial=trial + 1, workload=task, **load()))
                    for pos, d in enumerate(
                        schedule.order(model.DESIGNS, trial, schedule.TASKS.index(task), trace_seed)
                    ):
                        before = snapshot(c, d)
                        block(
                            c,
                            writer,
                            statements,
                            d,
                            task,
                            trial,
                            pos,
                            traces[task],
                            checks,
                            ledger,
                            m,
                        )
                        delta = [int(y - x) for x, y in zip(before, snapshot(c, d), strict=True)]
                        costs.append((task, trial + 1, d, *delta))
                    f.flush()
                    if task == "insert":
                        subtypes(c, n + len(traces[task]))
                    checks["writes"][f"{task}-{trial + 1}"] = {
                        d: w.verify_writes(c, d, task, traces[task]) for d in model.DESIGNS
                    }
        m["post_timing"] = load(True)
        table(
            out / "write-cost.csv",
            "workload trial design wal_bytes inserted updated hot_updated new_page",
            costs,
        )
        write(out / "order.json", ledger)
        write(out / "checks.json", checks)
        m["checksums"]["order"] = evidence.digest(out / "order.json")
        for study in ("plans", "startup", "controls", "extras", "service", "paced"):
            print(utc(), study)
            m["phase"] = study
            with cluster.server(root, True, autovacuum=study == "paced") as c:
                if study == "plans":
                    explain(c, out, statements, traces, m["run_id"])
                elif study == "startup":
                    startup.collect(c, out, traces, trace_seed, smoke, checks["reads"])
                elif study == "controls":
                    controls.collect(c, out, traces, trace_seed, smoke)
                elif study == "extras":
                    extras.collect(c, out, traces, trace_seed, smoke)
                else:
                    service.collect(c, out, traces, trace_seed, smoke, paced=study == "paced")


def execute(smoke, out, seed=48371, trace_seed=48371):
    out.mkdir(parents=True, exist_ok=False)
    files = evidence.sources()
    frozen = {
        "protocol": schedule.VERSION,
        "run_id": str(uuid.uuid4()),
        "started": utc(),
        "sources": files,
        "revision": evidence.identity(files),
        "rows": 10000 if smoke else 1000000,
        "trials": 2 if smoke else schedule.TRIALS,
        "seed": seed,
        "trace_seed": trace_seed,
        "extra": EXTRA,
        "smoke": smoke,
        "python": platform.python_version(),
        "psycopg": psycopg.__version__,
        "packages": {d: importlib.metadata.version(d) for d in ("psycopg", "psycopg-binary")},
    }
    write(out / "preflight.json", frozen)
    m = dict(
        **frozen,
        platform=platform.platform(),
        logical_cpu=os.cpu_count(),
        **hardware(),
        before=load(True),
        blocks=[],
        checksums={},
        phase="init",
    )
    try:
        print(utc(), "start", frozen["run_id"], frozen["revision"])
        measure(out, m)
        with (out / "samples.csv").open(newline="") as f:
            summary = list(evidence.summary(csv.DictReader(f)))
        table(out / "summary.csv", " ".join(summary[0]), (r.values() for r in summary))
        if files != evidence.sources():
            raise ValueError("collection code changed during execution")
        m.update(phase="complete", finished=utc())
        m["artifacts"] = {
            p.relative_to(out).as_posix(): evidence.digest(p)
            for p in sorted(out.rglob("*"))
            if p.is_file()
        }
        m["seal"] = evidence.identity(m)
        write(out / "manifest.json", m)
    except BaseException as exc:
        m.update(failed=utc(), error=type(exc).__name__, sqlstate=getattr(exc, "sqlstate", None))
        write(out / "failure.json", m)
        raise
    print(utc(), "done", out)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("full", "smoke"))
    cli.add_argument("out", type=Path)
    cli.add_argument("--seed", type=int, default=48371)
    cli.add_argument("--trace-seed", type=int, default=48371)
    args = cli.parse_args()
    execute(args.mode == "smoke", args.out, args.seed, args.trace_seed)
