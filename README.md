# PostgreSQL catalog benchmark

[Read the offline report](results/primary/report.html) ·
[Share the chart](results/primary/share.png) ·
[Compare all eight workloads](results/primary/matrix.svg)

Fetching full JSON by ID and counting products by brand put the same five designs in exactly
opposite order by median time. This held in both runs, but in only one of ten matched trial pairs.
The two fastest brand counts in the first run were nearly tied at 45.1 and 45.2 µs.

![Run 1 median times for ID lookups and brand counts across five schemas](results/primary/share.png)

One PostgreSQL 17.12 client used a million synthetic products. The lookup reused 100 warmed IDs
across five trials. Plain JSONB returned a prebuilt document. Relational used four subtype joins to
rebuild the response. The brand query returned a count. These results depend on the requested
response, indexes and cache state.

Download the project and open `results/primary/report.html` in a browser. The report embeds the
charts and typefaces. Pick a workload and switch runs or select Compare to see both medians and the
percentage change in latency. Longer bars are faster. Each bar shows the fastest median in its run
divided by the design’s median for that workload. A 50% bar means twice the latency. Export chart
saves the current view, the two-query Run 1 graphic or the eight-workload matrix. Keep the results
directories together for the evidence links. The [protocol](PROTOCOL.md) covers generation, schemas,
queries, timing and limitations.

## Verify the saved results

Python 3.13 can check the saved data without installing dependencies or running a database.

```sh
python3 -B -m unittest -v
shasum -a 256 -c SHA256SUMS
```

[Primary](results/primary/) and [repeat](results/repeat/) include raw timings, settings, plans and
correctness checks. Match samples to parameters by workload and one-based `probe`. The `seq` field
gives the execution position. Each [comparison](results/changes.csv) is relative to the primary run.
The median absolute change across 40 comparisons was 11.75%.

## Run the benchmark

Use a non-root account on macOS or Linux, Python 3.13 with `venv` and `pip`, and disk-backed storage
under `/tmp`. Allow at least 32 GiB free for a full run or 2 GiB for smoke. The recorded runs used
Python 3.13.2, Homebrew PostgreSQL 17.12 and APFS on macOS.

For one full run, execute the following from the repository root.

```sh
./bench full
```

The runner creates a local `.venv` and installs [pinned wheels](requirements.txt) from the network
or cache. It builds and validates the catalog, runs the trials, collects plans, removes the cluster
and writes a single-run report with verified measurements under `runs/`. The default directory name
includes a UTC timestamp. Each run needs a new directory.

For a quick database check, run a 10,000-product smoke test. Its 480 timings exercise the code with
incomplete order balancing. Only full runs support the findings.

```sh
./bench smoke runs/smoke
```

To compare two new full runs, execute these commands serially. The combined report goes to
`runs/a/report.html`.

```sh
./bench full runs/a
./bench full runs/b
python3 verify.py runs/a runs/b --csv runs/changes.csv
python3 report.py runs/a runs/b
```

### PostgreSQL setup

The runner looks for PostgreSQL 17.12 locally. To specify a location, use
`PG_BIN=/absolute/path/to/bin ./bench full`. If discovery fails, [build-postgres](build-postgres)
verifies the [source archive](https://ftp.postgresql.org/pub/source/v17.12/) with SHA-256 and builds
it under `.local-pg`. This requires curl, shasum, tar with bzip2, GNU make, a C compiler, bison,
flex and zlib development files. See the
[PostgreSQL build instructions](https://www.postgresql.org/docs/17/install-make.html). The source
build and Linux path remain untested here. GNU `cp` copies the full stopped cluster when reflinks
are unavailable.

Each run starts its own server on a private Unix socket under `/tmp`, disables TCP and ignores
existing PostgreSQL connection variables. Avoid heavy activity during timing. If a run fails,
inspect the error and discard partial results. After a forced interruption, check the printed
private path for a running server before removing it.

## Source checks and exports

For development use Python 3.13, Node.js 24 or 26 and npm. The lint tools are separate from the
benchmark.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
npm ci
PATH="$PWD/.venv/bin:$PATH" npm run lint
```

Ruff checks Python formatting, import order, modernization and likely errors. ShellCheck and shfmt
check the launchers. SQLFluff checks the standalone PostgreSQL storage query with a bound
placeholder. Tests compare generated SQL to the saved queries. Prettier, ESLint, Stylelint, HTML
Validate and markdownlint check presentation sources, rendered markup and prose. Markdown tables may
exceed 100 columns. Captured SQL, raw data and font licenses stay outside source formatters.

Regenerate the HTML and both SVGs with `python3 -B report.py results/primary results/repeat`. With
Chrome installed, `npm run png` renders the [social SVG](results/primary/share.svg) locally. The
[type directory](presentation/type/) includes the SIL Open Font Licenses.
