"""Manage a disposable PostgreSQL cluster and clone its stopped baseline."""

import os
import platform
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import psycopg

BIN = Path(os.environ.get("PG_BIN", "/nonexistent")).resolve()
ENV = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
SETTINGS = {
    "listen_addresses": "''",
    "port": 55438,
    "max_connections": 12,
    "shared_buffers": "384MB",
    "work_mem": "64MB",
    "maintenance_work_mem": "256MB",
    "max_wal_size": "4GB",
    "min_wal_size": "80MB",
    "checkpoint_timeout": "60min",
    "jit": "off",
    "max_parallel_workers_per_gather": 0,
    "max_parallel_maintenance_workers": 0,
    "default_statistics_target": 200,
    "autovacuum": "off",
    "track_io_timing": "on",
    "fsync": "on",
    "synchronous_commit": "on",
    "full_page_writes": "on",
    "wal_level": "replica",
    "plan_cache_mode": "force_custom_plan",
    "timezone": "'UTC'",
    "unix_socket_permissions": "0700",
}


def program(name, *args):
    return subprocess.check_output([BIN / name, *args], env=ENV, text=True).strip()


def init(root):
    version = program("postgres", "--version")
    if version.split()[2] != "17.12":
        raise RuntimeError(f"Expected PostgreSQL 17.12, got {version}")
    base = root / "base"
    program(
        "initdb",
        "-D",
        base,
        "--encoding=UTF8",
        "--locale=C",
        "-U",
        "bench",
        "--auth-local=trust",
        "--auth-host=reject",
    )
    with (base / "postgresql.conf").open("a") as f:
        for key, value in SETTINGS.items():
            f.write(f"\n{key} = {value}")
        f.write(f"\nunix_socket_directories = '{root}'\n")
    return version


def clone(root, target):
    base = root / "base"
    if (base / "postmaster.pid").exists() or target.exists():
        raise RuntimeError("Need a stopped baseline and a fresh destination")
    flags = ["-cR"] if platform.system() == "Darwin" else ["-R", "--reflink=auto"]
    subprocess.run(["cp", *flags, base, target], check=True)


@contextmanager
def server(root, snapshot=False, autovacuum=False):
    data = root / ("trial" if snapshot else "base")
    if snapshot:
        clone(root, data)
    log = root / "pg.log"
    try:
        options = ["-o", "-c autovacuum=on"] if autovacuum else []
        program("pg_ctl", "-D", data, "-l", log, "-w", "-t", "120", *options, "start")
        with psycopg.connect(
            host=str(root),
            port=55438,
            user="bench",
            dbname="postgres",
            autocommit=True,
            prepare_threshold=None,
        ) as conn:
            if Path(conn.execute("SHOW data_directory").fetchone()[0]).resolve() != data.resolve():
                raise RuntimeError("Unexpected server")
            yield conn
    except BaseException:
        if log.exists():
            print(log.read_text()[-1200:])
        raise
    finally:
        if (data / "postmaster.pid").exists():
            program("pg_ctl", "-D", data, "-w", "-m", "fast", "stop")
        if snapshot:
            shutil.rmtree(data)


@contextmanager
def workspace(smoke):
    for key in list(os.environ):
        if key.startswith("PG") and key != "PG_BIN":
            del os.environ[key]
    parent = Path("/tmp").resolve()
    free = shutil.disk_usage(parent).free
    if free < (2 if smoke else 32) * 2**30:
        raise RuntimeError(f"Insufficient space on {parent}")
    root = Path(tempfile.mkdtemp(prefix="catalog-", dir=parent))
    print("Disposable cluster", root)
    try:
        yield root, free
    finally:
        if any(root.glob("*/postmaster.pid")):
            print("Check remaining cluster manually:", root)
        else:
            shutil.rmtree(root)
