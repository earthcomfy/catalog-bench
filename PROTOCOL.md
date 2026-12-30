# Measurement protocol · `equal-lag-v2`

The measurement plan was set before collection. Measure one PostgreSQL client performing
[eight operations](#workloads-and-parameters) on [five layouts](#catalog-and-schemas) of identical
products. Report latency, variation and physical size separately. The workload covers a freshly
vacuumed catalog and short write bursts.

## Environment

- Use seed 48371, 1,000,000 baseline products and 128 reserved payloads. Smoke uses 10,000 products,
  two trials and shorter traces to exercise the code.
- Pin PostgreSQL 17.12 and Psycopg 3.2.9. Initialize a fresh UTF-8 cluster with C locale. Disable
  TCP and use local trust on a private Unix socket inside a mode-0700 directory.
- Use logged tables with `fsync`, full-page writes and synchronous commit enabled. Hardware behavior
  on power loss is untested.
- Use one session, one outstanding operation, read committed isolation and custom plans. Disable
  prepared statements, parallel queries, parallel index builds and JIT.
- Set shared buffers to 384 MiB, `work_mem` to 64 MiB, `maintenance_work_mem` to 256 MiB, maximum
  WAL size to 4 GiB and checkpoint timeout to 60 minutes. Disable autovacuum only in the disposable
  cluster. Run `VACUUM ANALYZE` on each loaded, indexed table with statistics target 200. Sampled
  statistics can vary between builds.
- Record [settings](results/primary/settings.json), platform, free disk and load. On macOS sample
  CPU idle and swap before setup, before reads, between phases and after writes. Block-level load
  averages include the benchmark. Leave unrelated processes running. There is no cache purge,
  exclusive host, pinned core or fixed CPU frequency.

## Baseline checks

1. Load by ascending ID. Measure storage before writes, including every subtype and excluding
   staging and cluster overhead. For each relation, sum table forks excluding TOAST, TOAST table
   forks excluding indexes, and all indexes including TOAST indexes. Require equality with
   `pg_total_relation_size`. See [storage.sql](storage.sql).
2. Check product and subtype counts. Compare the SHA-256 digest of each layout’s ordered PostgreSQL
   `COPY` text stream of IDs and canonical JSONB against the source. Record serialized byte sizes,
   categories and sparse-field counts.
3. Save a shared [trace](results/primary/traces.json) per workload. Compare complete point records,
   including null versus missing, and check both counts and ordered matching IDs for every filter.
   Reject failed or partial runs.

## Trial order and warmup

Checkpoint after validation. Run all reads before writes. For each phase, rotate workload order
cyclically across five trials. Rotate design order with a workload-specific offset. Every design
occupies each position once per workload. Predecessor pairs can still differ.

In each filter block, warm every distinct probe once, then time each once in the same order. For _k_
probes, exactly _k_ − 1 other queries intervene between a probe’s warmup and measurement. This fixes
the gap in operations. Elapsed time, working-set overlap and cache residency can differ.

Each digit below is a one-based trace ID. All five designs use the same [permutations](schedule.py),
selected before timing.

| Filter                                 | Trial 1 | Trial 2 | Trial 3 | Trial 4 | Trial 5 |
| -------------------------------------- | ------- | ------- | ------- | ------- | ------- |
| Brand, category + warranty term, price | 12345   | 45231   | 31524   | 24153   | 53412   |
| Category                               | 1243    | 3421    | 4132    | 2314    | 4312    |
| Smoke, all filters                     | 12      | 21      | —       | —       | —       |

Each five-probe filter covers every position once per probe, varies predecessor pairs and avoids
tracking any design’s position exactly. Each category has equal weight and covers all four positions
in the first four trials. Trial five adds one exposure per category.

For points, warm the same 100 IDs in trace order, then fetch the complete JSON responses in that
order each trial. The three document designs return stored JSONB, hybrid assembles the outer object
and relational uses four subtype joins. Smoke uses 10 IDs. There is no cold-read comparison.

## Write trials

Stop the baseline cleanly after reads. Warm all writes once on a discarded physical clone. For each
write workload in each trial, copy the same stopped baseline again, using copy-on-write where
supported. The five schemas share that clone, WAL and OS cache.

Before each design block, read the 100 target records or staged inputs by key. Execute 100 distinct
single-statement transactions per design. After all designs finish, check every written document
against the independently transformed source, count subtype rows after inserts and discard the
clone. Fresh shared buffers, secondary indexes and first writes after checkpoint can affect startup
cost. GIN pending-list cleanup and other maintenance can occur later.

## Clock and records

Use `perf_counter_ns` around `execute` and `fetchall` over the local socket with autocommit. Client
wall time includes adaptation, planning, execution, transfer, decoding and write commits. Exclude
connections, warmup, parameter selection, validation and logging. Disable Python cyclic garbage
collection during each measured block. Reporting microseconds does not imply microsecond accuracy.

Check returned IDs or counts outside timing. Log discarded writes, block lookups and executed warmup
and timed IDs in [order.json](results/primary/order.json). Record both sequence and probe ID in each
[sample](results/primary/samples.csv). Check both against the schedule and bind each count to its
original probe.

After timing, collect `EXPLAIN (ANALYZE, BUFFERS, WAL, FORMAT JSON)` on a separate clone for probe 1
of every workload and design, plus the operator controls. Plans execute writes in workload order.
These examples cannot establish the distribution of timed plans. Exclude plan times from latency
summaries.

## Reporting and replication

Run two fresh builds serially without application traffic on the cluster, concurrent benchmarks,
other development work or interactive testing during timing. Keep all observations, including busy
periods. Never retry selectively, replace noisy trials or choose the faster run.

For each design and workload report the sample count, pooled median, range of trial medians and
nearest-rank p95 only for _n_ ≥ 100. A full run has 20 observations per design for category, 25 for
each other filter and 500 for points and each write workload. Totals are 10,475 per full run and 480
per smoke run. Compare runs using separate medians and percentage changes relative to the first.
Reused probes are correlated, so interpret close rankings cautiously.

Plain JSONB and GIN share document shape and predicates. Plain JSONB and expression indexes share
the numeric range query. For the other three filters, expression indexes change both index and
operator. Inspect [alternate operators](results/primary/controls.json) as diagnostics only. Matched
B-tree keys across relational, hybrid and expression layouts still leave differences in row width,
validation, index-only scans and response construction.

These measurements cover full JSON responses and staged JSON inserts. They cannot predict partial
projections, shop-wide joins, sustained throughput, contention, replication, other devices or
production latency.

## Recorded runs

The primary run and repeat used fresh clusters on the same Apple M4 with 10 logical CPUs, 16 GiB RAM
and an APFS data volume. Both shared the OS cache. Pre-timing CPU idle was 68.58% and 50.34%, with
about 11–12 GiB of swap occupied. One-minute load averages at block boundaries ranged from 3.88 to
5.53 and 5.37 to 9.63. These readings cannot isolate the effects of other applications, memory
pressure or filesystem behavior. See the [primary manifest](results/primary/manifest.json) and
[repeat manifest](results/repeat/manifest.json).

Both runs on December 30, 2026 UTC passed the catalog, membership, missing/null and post-write
checks. Setup SQL, queries, controls, [traces](results/primary/traces.json),
[order logs](results/primary/order.json), correctness records and storage totals matched byte for
byte. Each run retained 10,475 observations, 40 representative plans and nine operator controls.

The report ranks the five pooled medians for each query in ascending order, before rounding. A
complete reversal requires strict opposite orderings with no ties. For the descriptive trial
comparison, match the two queries by trial number within each run and repeat the ranking on trial
medians. These pairs do not represent independent experiments.

## Catalog and schemas

[model.py](model.py) generates the [setup SQL](results/primary/setup.sql) for five schemas. Each
exposes a `canonical(id, doc)` view of the same products. All tables are logged. The shared staging
table `public.source(id, doc)` holds the reference catalog and 128 reserved insert payloads. Storage
totals exclude this table. [Timed inserts](#workloads-and-parameters) include reading its prebuilt
JSONB and extracting any typed fields.

### Synthetic products

Product IDs are consecutive positive `bigint` values starting at 1. The 16 bytes of MD5 over the
ASCII string `seed:id` supply deterministic draws independent of scan order. The seed is 48371. The
table gives generation rules. The [manifest](results/primary/manifest.json) records the observed
distribution.

| Field          | Rule                                                                                                                                                                               |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Category       | Apparel 108/256, electronics 72/256, home 51/256, sports 25/256                                                                                                                    |
| Subtype fields | Apparel has size and fabric, electronics has watts and connector, home has width in mm and finish, sports has weight in grams and activity. Each product omits the other six keys. |
| Brand          | 51/256 of draws sample IDs 1–16. The rest sample IDs 1–4096.                                                                                                                       |
| Title          | One of six prefixes, a category-specific noun and the unique ID                                                                                                                    |
| Price          | Scale a uniform 16-bit draw to integer cents starting at 500. Exclusive upper bounds are 15,500 for apparel, 99,500 for electronics, 50,500 for home and 29,500 for sports.        |
| Stock          | Zero on 26/256 of draws, otherwise 1–499                                                                                                                                           |
| Reviews        | Square a byte, divide by 16 and round down to get 0–4,064                                                                                                                          |
| Warranty       | Nested term of 0, 3, 6, 12, 24, 36, 48 or 60 months. Twelve months is most common. The rarest terms are 48 and 60 months at 8/256 and 5/256.                                       |
| Note           | Missing on 154/256 of draws, JSON null on 13/256, otherwise one of three strings                                                                                                   |
| Description    | Repeat 26 ASCII bytes 1–5 times. For every 64th ID, concatenate 128–192 digest blocks of 32 hex characters each, using a distinct input per block.                                 |

Exactly 15,625 of one million products have 4,096–6,144-byte descriptions. The low-repetition filler
exercises PostgreSQL’s TOAST storage and may compress differently from real catalog text. These
lengths describe the field alone. Serialized document size and allocated storage are measured
separately.

The catalog models skewed brands and categories, category-dependent prices, sparse keys and a long
tail of product sizes. It omits supplier-specific correlations, seasonal traffic, natural-language
search and observed customer behavior.

### Five layouts

- **Relational (`rel`)** stores common fields in one row and category fields in one of four typed
  subtype tables. Each subtype has a primary key and a foreign key to the product. A presence flag
  distinguishes a missing note from a null note. The view joins all four tables and builds JSONB. A
  single insert statement uses data-modifying CTEs to route each product to one subtype.
- **Plain JSONB (`plain`), JSONB + GIN (`gin`) and JSONB + B-trees (`expr`)** store identical
  documents and primary keys. Only the secondary indexes differ.
- **Hybrid (`hybrid`)** stores category, brand, title, price and stock in typed columns. The `attrs`
  object holds reviews, warranty, description, any note and the subtype fields. The view rebuilds
  the outer object.

All five require a positive `bigint` key, one of four categories, strings for title and description,
and nonnegative 32-bit integers for price, brand, stock, reviews and warranty months. Notes allow
text, null or omission. Strict JSONPath checks enforce required JSON values and numeric types.

The generator emits integer spellings. Outside that contract, an integral JSON number with a decimal
point can fail an integer text cast. Relational subtype fields are mandatory on each subtype row,
but foreign keys alone cannot ensure exactly one correct subtype. The load and insert statements
choose it. JSON permits flexible subtype keys. The [validation checks](#baseline-checks) compare
every baseline record and each write target with the source.

### Indexes beyond the product primary key

| Design   | Indexes                                                                                                           |
| -------- | ----------------------------------------------------------------------------------------------------------------- |
| `rel`    | Four subtype primary keys and B-trees on brand, price, category and (category, months)                            |
| `plain`  | None                                                                                                              |
| `gin`    | One whole-document GIN using `jsonb_path_ops`                                                                     |
| `expr`   | Four B-trees on extracted brand, price, category and (category, nested months), casting numeric values to integer |
| `hybrid` | B-trees on brand, price, category and (category, extracted integer months)                                        |

A standalone category index can be smaller than the composite index with the same leading key. All
three targeted designs have both [indexes](results/primary/indexes.csv). Heap visibility and
opportunities for index-only scans still differ.

GIN supports containment across paths beyond the selected B-tree keys. It provides no ordered
numeric range index, and its pending list can defer maintenance beyond a short insert burst. New
predicates may require new B-trees. Both update workloads change reviews inside JSONB in four
layouts. Moving reviews to a hybrid column would change that comparison.

## Workloads and parameters

Each design replays the same [parameters](results/primary/traces.json) in each trial. The
[schedule](#trial-order-and-warmup) varies filter order. Counts below are timed operations per
design per trial. Five trials repeat the same requests, so the timings are correlated.

| Workload       | Count | Operation and selection rule                                                                                                                                                                                     |
| -------------- | ----: | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `point`        |   100 | Return `(id, doc::text)` by primary key. Include the first ID for each note state (missing, JSON null, string) and one random large product if distinct. Sample uniformly to reach 100 unique IDs, then shuffle. |
| `selective`    |     5 | Count products for one brand. Sample 256 products without replacement and take the first five distinct brand IDs ≥ 100 to exclude popular brands.                                                                |
| `broad`        |     4 | Count products in one category. Query apparel, sports, electronics and home once each.                                                                                                                           |
| `nested`       |     5 | Count products matching both category and warranty months. Use apparel/60, sports/48, electronics/60, home/48 and electronics/48.                                                                                |
| `range`        |     5 | Count prices in `[low, low + 100)` cents. Sample distinct lower bounds from 5,000 through 10,000 cents in steps of 100.                                                                                          |
| `insert`       |   100 | Fetch one staged JSONB record by ID, insert it and return the ID. Use the first 100 IDs after the baseline.                                                                                                      |
| `update`       |   100 | Add one to a product’s review count and return its ID. Sample distinct IDs uniformly, excluding multiples of 64.                                                                                                 |
| `large_update` |   100 | Apply the same increment to products with long descriptions. Sample 100 distinct IDs divisible by 64 from 15,625 eligible products and reuse those IDs across five trials.                                       |

Smoke runs use two trials, 10 operations per point or write workload and two per filter. The
large-product workload reuses 10 of 156 eligible IDs.

### What the clock includes

**Point reads.** One local client receives a complete JSON document for each warmed ID. The three
document designs return stored JSONB as text. Hybrid assembles the outer object. Relational joins
four subtype tables and assembles the full response. Asking for a few typed fields would change the
work.

**Counts.** Each query returns one number without pagination or limits. For brand, category and
warranty filters, all designs receive one bound JSON parameter. Plain JSONB and GIN use containment
(`@>`). The other designs extract constants from the parameter and compare scalar values.
[Diagnostic queries](results/primary/controls.json) switch operators on the document designs outside
timing. All five compare prices as integer cents.

**Writes.** Each statement commits separately. Insert timing includes the staging lookup, any
conversion to typed fields and the relational subtype insert. Payload generation and upload happen
outside timing. Updates change a scalar in the relational design. In all three full-document designs
and the hybrid, the review count shares a JSONB value with the description. Indexes on that value
can add work even without a dedicated reviews B-tree. GIN also covers reviews directly.

### Validation

Before timing, compare points against the baseline source by ID and complete JSON text,
distinguishing missing notes from JSON nulls. For each filter, check the count and the entire list
of matching IDs in ascending order. Only validation builds these lists.

After each write batch, fetch all target records in ID order and require each key exactly once.
Compare every field with the source after independently applying the intended change in Python. Hash
the ordered records as UTF-8, each with its ID, a tab, canonical JSON text and a newline. This
checks targeted products after the batch without rescanning the catalog after each commit.
