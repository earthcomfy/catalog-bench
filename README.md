# PostgreSQL catalog benchmark

**Plain JSONB served full products faster than either typed layout. For brand counts, querying an
indexed, generated integer column beat indexing the same JSONB expression.** The chart shows two of
eight requests on a million synthetic products.

[![Median latency for warmed lookups and low-frequency brand counts on eight PostgreSQL layouts](results/primary/share.png)](results/primary/share.png)

[All eight workloads](results/primary/matrix.svg) · [Offline report](results/primary/report.html) ·
[Protocol](PROTOCOL.md)

Download the project and open `results/primary/report.html` in a browser. Choose a workload, switch
runs or select Compare. Expand the tables for SQL, plans, trial medians, storage, write costs and
concurrency tests. The charts and typefaces work offline. Keep the results directories together for
evidence links.

[Ordered pages](#why-an-ordered-page-can-be-slow) ·
[Matched updates](#why-the-location-of-the-review-count-matters) ·
[Reproduction](#run-the-benchmark)

## What held up across builds

Each ratio divides the first layout’s median time by the second’s. A ratio of 2× means the second
layout took half as long. Runs 1 and 2 started from scratch with identical seeds. The
[third build](results/variation/report.html) changed both data and request seeds. Its results are
separate.

| Request and time ratio                             |   Run 1 |   Run 2 | New seeds | Trials favoring second, runs 1–2 | Clears threshold |
| -------------------------------------------------- | ------: | ------: | --------: | -------------------------------: | ---------------: |
| Full JSON by ID · four joins / plain JSONB         |   3.92× |   3.94× |     4.03× |                            16/16 |              Yes |
| Full JSON by ID · one typed row / plain JSONB      |   1.76× |   1.75× |     1.81× |                            15/16 |              Yes |
| Brand count · plain JSONB / GIN                    | 821.52× | 777.94× |   877.29× |                            16/16 |              Yes |
| Brand count · expression / generated brand         |   2.42× |   3.16× |     2.79× |                            16/16 |              Yes |
| Ordinary review update · JSONB / typed counter     |   1.08× |   0.99× |     1.03× |                             8/16 |               No |
| Long product review update · JSONB / typed counter |   1.80× |   1.84× |     1.77× |                            16/16 |              Yes |

These timings come from one shared host. Load and swap use changed between builds, particularly
during the first run. The [threshold](PROTOCOL.md#primary-comparisons) requires the same direction
and gaps above both 5% of the faster median and 1 µs in each matched build. Trial counts compare
medians within a trial. The same probes recur, so these counts describe consistency without
establishing statistical significance.

- **Response shape matters.** One local client fetched the same complete JSON text for 100 warmed
  IDs. The four-join layout reconstructed the response. A single typed row narrowed the gap. A
  lookup that fetched just ID, title and price took about 24–25 µs for both the subtype layout and
  plain JSONB in the two matched diagnostic runs. Neither needed a join for that projection or for
  brand counts.
- **The main brand test is narrow.** It uses five brands per build, all with IDs ≥ 100. Plain and
  GIN run the same containment predicate. The
  [generated brand plan](results/primary/plans/generated-selective.json) counts directly from an
  integer index with zero heap fetches on this replay. Check the report for popular and absent
  brands, changes after writes, and the cost of adding a new filter.
- **Writes depend on product size.** In the two hybrids, moving reviews into an integer column
  helped updates to long products in all three builds. For ordinary products the pooled direction
  changed. The two samples target different products. A separate insert experiment varies
  description length on matched IDs.
- **Bursts are sensitive to order and host load.** The short client tests ran once per layout and
  mode in sequence. The two matched builds share an order. Only GIN has a pending-list observer. The
  typed-counter hybrid led the two closed-loop repeats and came last with changed seeds. The paced
  runs enabled autovacuum but recorded no product-table autovacuum completions during the bursts.
  Explicit vacuum followed each burst. These tests cannot establish long-term capacity.

The category counts also show why a single median can mislead. With identical containment
predicates, GIN took 7–21% longer than plain JSONB for apparel, the largest category. For sports,
the smallest, it took 28–45% less time. These ranges span the three builds. See the per-category
medians in the report’s SQL and query plans section.

## Why an ordered page can be slow

In the original [first build](results/primary/controls-study.json) and
[repeat](results/repeat/controls-study.json), the same GIN query returned the same 20 listings for
brand 3620. Median latency jumped from **198 µs to 15.4 ms**. There were only three timed calls per
build. Separate replays showed a bitmap scan and sort in the first build. In the repeat PostgreSQL
walked the primary key in ID order and filtered out 109,872 rows. Those replays cannot identify the
plan for each timed call.

### Testing the index and the query together

A [follow-up](listings.py) rebuilt the million products three times. For each page the client
requested ID, title and price, ordered by ID with a limit of 20. The table shows medians in µs for
the two matched builds, separated by a slash. Pages cover five low-frequency brands. Total storage
includes indexes and uses the first build.

| Layout                          |             Page µs | Full JSON by ID µs | Staged insert µs |   MiB |
| ------------------------------- | ------------------: | -----------------: | ---------------: | ----: |
| Plain JSONB                     | 18,534.9 / 17,697.5 |        31.9 / 31.4 |      82.1 / 84.0 | 500.1 |
| JSONB + GIN                     |       185.0 / 183.5 |        32.0 / 27.8 |      83.6 / 86.9 | 589.6 |
| GIN + ordered B-tree            |         50.7 / 48.9 |        32.1 / 28.9 |    310.3 / 320.3 | 619.7 |
| JSONB + ordered B-tree          |         47.0 / 47.4 |        32.5 / 27.3 |    304.0 / 304.7 | 530.2 |
| Typed · brand                   |        100.4 / 97.6 |        50.5 / 50.2 |    447.5 / 511.6 | 321.4 |
| Typed · brand + stored response |         91.1 / 99.9 |        34.0 / 31.3 |    479.7 / 538.4 | 767.3 |
| Typed · ordered                 |         44.7 / 44.5 |        50.9 / 49.0 |    495.6 / 569.1 | 344.8 |
| Typed · covering                |         42.1 / 42.2 |        50.9 / 51.6 |    531.3 / 526.7 | 375.5 |

- **The ordered key helped when the query used it.** Plain JSONB and GIN used containment. The
  ordered document layouts used scalar equality with a B-tree on the integer brand expression and
  ID. Keeping GIN alongside it cost about 90 MiB more than the ordered index alone. Both ordered
  document layouts paid higher median insert costs than GIN alone in these short bursts.
- **The same table produced different plans.** We ran `ANALYZE` 12 times per build on unchanged data
  and replayed the five rare pages after each sample. On the table with both indexes, forced generic
  containment plans scanned the primary key in all 180 replays. Scalar equality used the ordered
  index in all 180 generic and 180 custom replays. With GIN alone and custom plans, six of 180
  rare-page replays used the primary key. In those six samples the histogram contained one interior
  entry for the brand and PostgreSQL estimated 5,025 matches. With zero interior hits it
  estimated 100. These replays share the same tables and statistics samples.
- **Storing a second copy traded space for lookup time.** A trigger rebuilt the JSONB response on
  each insert and update. The copy brought full lookups close to plain JSONB and more than doubled
  the typed table’s footprint. The ordered typed layout replaced its brand index with (brand, ID).
  The covering variant also stored title and price.

The [offline report](results/primary/report.html#listings) includes the changed-seed build, popular
brand, trial ranges, write costs and replay details. The third build also faced heavier host load.
Separate evidence files contain its [timings and plans](results/listings/variation/evidence.json.gz)
and those for the [first](results/listings/primary/evidence.json.gz) and
[second](results/listings/repeat/evidence.json.gz) builds. Compare layouts within a build.

## Why the location of the review count matters

The [matched update test](results/review-updates/review_updates.json) changed only description
length, review storage, fillfactor and the warranty index. Both hybrids incremented the same 256
product IDs on fresh 4,096-row tables. The second pass reversed the configuration order.

With 5,120-byte descriptions, fillfactor 80 and no warranty index, **both layouts made all 256
updates on the same heap pages using HOT**. Even then the JSONB counter inserted 768 new TOAST
chunks per pass. The typed counter inserted none. Median latency was 137 and 136 µs for JSONB versus
72 and 75 µs for typed reviews. Short descriptions at the same settings narrowed the gap to a few
microseconds. Adding the warranty expression index prevented HOT updates to the JSONB attributes.
See [the full comparison](results/primary/report.html#length) for page moves, HOT, WAL and latency.
These small tables had no explicit checkpoint before the updates.

## What happened during background maintenance

A [separate test](results/sustained/manifest.json) used 50,000 products and two clients with the
same mix of full reads, five-ID lists and review increments. Half the writes targeted one shared
product. No request searched the GIN index. Setup vacuumed and analyzed the baseline before cloning.
No manual vacuum ran during warmup or measurement. Each clone handled 10,000 warmup calls, then
160,000 timed calls without resetting the data. Two runs per layout reversed the order.

The four measured windows lasted **5.45–6.53 seconds**. Plain JSONB generated about 36 MiB of
cluster WAL in each window and GIN generated 88–91 MiB. The plain table completed six background
vacuums per window and GIN completed three and four. The normal 4 MiB GIN limit stayed in place. A
one-second autovacuum launcher interval and 5% vacuum scale factor accelerated maintenance. These
windows show maintenance in progress, with no evidence of equilibrium or what caused any individual
delay.

See the [standalone protocol and runner](sustain.py) and
[raw calls](results/sustained/calls.csv.gz). The report’s background maintenance section includes
latency, throughput and WAL by window.

## Verify the saved results

Python 3.13 can check the saved data without installing dependencies or running a database.

```sh
python3 -B -m unittest -v
python3 -B verify.py --maintenance results/sustained
python3 -B verify_listings.py results/listings
python3 -B review_updates.py verify results/review-updates
shasum -a 256 -c SHA256SUMS
```

[Run 1](results/primary/), [run 2](results/repeat/) and [seed variation](results/variation/) each
contain 26,816 core calls, 193 plan replays and separate diagnostics. Match sample `probe` to the
one-based parameter index for its workload. The `seq` field gives execution position. See the
[paired changes](results/changes.csv) and [collection log](results/attempts.json).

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

For a quick database check, run a 10,000-product smoke test. Its 768 timings exercise the code with
incomplete order balancing. Only full runs support the findings.

```sh
./bench smoke runs/smoke
```

To reproduce all three full builds, execute these commands serially. The combined report goes to
`runs/a/report.html`.

```sh
./bench full runs/a
./bench full runs/b
./bench full runs/c 92717 82717
python3 verify.py runs/a runs/b --csv runs/changes.csv
python3 report.py runs/a runs/b --variation runs/c
```

For the separate experiments, use the same environment after running `./bench`. Set `PG_BIN` to the
directory containing PostgreSQL 17.12. The optional `pgstattuple` and `pg_visibility` extensions
supply pending-list and visibility observations. The minimal source build below omits these
extensions.

```sh
export PG_BIN=/absolute/path/to/bin
.venv/bin/python -B sustain.py run runs/maintenance
.venv/bin/python -B review_updates.py run runs/review-updates
.venv/bin/python -B listings.py full runs/listings/primary 1
.venv/bin/python -B listings.py full runs/listings/repeat 2
.venv/bin/python -B listings.py full runs/listings/variation 3
python3 -B verify_listings.py runs/listings
python3 -B report.py runs/a runs/b --variation runs/c --sustained runs/maintenance \
  --listings runs/listings --updates runs/review-updates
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
existing PostgreSQL connection variables. Avoid heavy activity during timing. If a run fails, retain
the failure record and start again in a new directory. After a forced interruption, check the
printed private path for a running server before removing it.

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

Regenerate the reports and SVGs from the saved data.

```sh
python3 -B report.py results/primary results/repeat \
  --variation results/variation --sustained results/sustained \
  --listings results/listings --updates results/review-updates
```

With Chrome installed, `npm run png` renders the [social SVG](results/primary/share.svg) locally.
The [type directory](presentation/type/) includes the SIL Open Font Licenses.
