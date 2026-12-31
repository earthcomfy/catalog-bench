# Catalog measurement protocol

The primary comparison measures client latency for eight ways to store and serve the same synthetic
products. The unit of replication is a fresh database build. Calls inside a block share a session,
parameters and cache history.

## Collection plan

Use protocol `catalog-crossover-v3`. Run three full builds serially on one machine with no other
deliberate benchmark load. Use both catalog and trace seed 48371 for the first two. Use catalog seed
92717 and trace seed 82717 for the third. The third is a joint sensitivity check on data, requests
and schedule. It cannot isolate the effect of one seed. Keep it separate from the matched repeat.
Use a fixed budget of eight trials per build to balance design transitions. Smoke runs check
execution and estimate cost only.

Record an ID, start time, inputs, package versions and hashes of the protocol and collection files
before initialization. Reject changes during collection. Use fresh output directories. Retain the
status of each attempt, including failures. Stop on error without retrying individual requests.
Restart an unsuccessful build from scratch. If the measurement procedure changes, start a new
series. Hash all raw artifacts and the summary before rendering. These local integrity checks detect
accidental changes. They cannot authenticate the machine, establish an external timestamp or rule
out omitted attempts.

## Primary comparisons

Compare full-document latency for plain JSONB against each typed layout, and brand counts for plain
against GIN and expression against generated. Compare review increments in the two hybrid layouts.
Report both the size and direction of differences in each build. Treat a gap as practically
interesting here only when it exceeds both 5% of the faster median and 1 µs in both matched builds
with the same direction. Inspect the eight paired trial medians and sensitivity build before
generalizing. This reporting threshold is a convention, with no business cost model or significance
test. All other contrasts are exploratory.

Compute medians by sorting integer nanoseconds and adding the two central values, using the center
twice for odd sizes. Divide by 2,000 for microseconds. Equal sums tie. Keep every observation,
including the first after warmup and the long insert. Pool within one design, workload and build
only. Show min and max of trial medians as a descriptive range. For at least 100 calls, use the
nearest rank at or above 95% for p95. Totals exclude inter-call gaps. Ratios divide unrounded
medians. Repeat change is 100 × (repeat / primary − 1). Ranks alone obscure small gaps and repeated
calls are correlated. Two matched builds do not estimate uncertainty across machines.

## Environment

- Use 1,000,000 baseline products and 128 reserved payloads. Smoke uses 10,000 products, two trials
  and shorter traces to exercise the code.
- Pin PostgreSQL 17.12 and Psycopg 3.2.9. Initialize a fresh UTF-8 cluster with C locale. Disable
  TCP and use local trust on a private Unix socket inside a mode-0700 directory.
- Use logged tables with `fsync`, full-page writes and synchronous commit enabled. Hardware behavior
  on power loss is untested.
- For core timings use one session, one outstanding operation, read committed isolation and custom
  plans. Disable prepared statements, parallel queries, parallel index builds and JIT.
- Set shared buffers to 384 MiB, `work_mem` to 64 MiB, `maintenance_work_mem` to 256 MiB, maximum
  WAL size to 4 GiB and checkpoint timeout to 60 minutes. Disable autovacuum in the core cluster.
  Run `VACUUM ANALYZE` on each loaded, indexed table with statistics target 200. Sampled statistics
  can vary between builds.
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

## Synthetic products

Product IDs are consecutive positive `bigint` values starting at 1. The 16 bytes of MD5 over the
ASCII string `seed:id` supply deterministic draws independent of scan order. The table gives
generation rules. The [manifest](results/primary/manifest.json) records the observed distribution.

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

## Layouts

All layouts have a bigint product primary key. Compare [generated DDL](results/primary/setup.sql)
with the actual [index inventory](results/primary/indexes.csv). Index main-fork sizes exclude
auxiliary forks. The per-step build clock includes client overhead in fixed load order with warm
staging data.

| Code      | Representation and secondary indexes                                                                                                                                       |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| rel       | Typed products with four subtype tables keyed by product ID. Rebuild the document with four left joins. B-trees on brand, price, category and (category, warranty months). |
| flat      | One typed row with the same four indexes. Each subtype column must be present in its category and absent elsewhere. Rebuild the response without joins.                    |
| plain     | One complete JSONB document, primary key only.                                                                                                                             |
| gin       | Same document with a whole-document GIN index using `jsonb_path_ops`.                                                                                                      |
| expr      | Same document with four B-trees on expressions matching the typed search keys.                                                                                             |
| generated | Same document with a stored generated integer brand, queried and indexed directly. Keep the three other expression indexes.                                                |
| hybrid    | Typed category, brand, title, price and stock, with remaining attributes in JSONB. Four B-trees, including an expression for warranty months.                              |
| hot       | As hybrid with reviews moved from attributes into an integer column. Reinsert the count in the response.                                                                   |

Typed rows distinguish absent notes from null with a presence flag. Subtype foreign keys enforce
product existence. The generator and verification supply stronger guarantees than the schema alone,
including correct subtype membership. JSON checks cover required fields and selected types. The
layouts do not enforce identical constraints on arbitrary future inputs.

## Workloads and parameters

Each design replays the same [parameters](results/primary/traces.json) in each trial. The
[schedule](#trial-order-and-warmup) varies filter order. Counts below are timed operations per
design per trial. Eight trials repeat the same requests, so the timings are correlated.

| Workload       | Count | Operation and selection rule                                                                                                                                                                                     |
| -------------- | ----: | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `point`        |   100 | Return `(id, doc::text)` by primary key. Include the first ID for each note state (missing, JSON null, string) and one random large product if distinct. Sample uniformly to reach 100 unique IDs, then shuffle. |
| `selective`    |     5 | Count products for one brand. Sample 256 products without replacement and take the first five distinct brand IDs ≥ 100 to exclude popular brands.                                                                |
| `broad`        |     4 | Count products in one category. Query apparel, sports, electronics and home once each.                                                                                                                           |
| `nested`       |     5 | Count products matching both category and warranty months. Use apparel/60, sports/48, electronics/60, home/48 and electronics/48.                                                                                |
| `range`        |     5 | Count prices in `[low, low + 100)` cents. Sample distinct lower bounds from 5,000 through 10,000 cents in steps of 100.                                                                                          |
| `insert`       |   100 | Fetch one staged JSONB record by ID, insert it and return the ID. Use the first 100 IDs after the baseline.                                                                                                      |
| `update`       |   100 | Add one to a product’s review count and return its ID. Sample distinct IDs uniformly, excluding multiples of 64.                                                                                                 |
| `large_update` |   100 | Apply the same increment to products with long descriptions. Sample 100 distinct IDs divisible by 64 from 15,625 eligible products and reuse those IDs across eight trials.                                      |

Smoke runs use two trials, 10 operations per point or write workload and two per filter. The
large-product workload reuses 10 of 156 eligible IDs.

## Trial order and warmup

Complete all read trials first. Rotate a seeded workload permutation within each phase. For each
workload independently, shuffle design labels and row order in an eight-row Williams design. Start
from offsets 0, 1, −1, 2, −2, 3, −3, 4 and add each shift modulo eight. Every design occupies each
position once and follows every other design once within a workload. Earlier cache history and
transitions across workloads remain uncontrolled.

Generate a common probe order for all designs in a workload and trial. For point and write trials,
rotate a seeded permutation by eight shuffled offsets spaced across the trace. For filters, shuffle
each cycle of rotations and its shifts. Four categories complete two cycles. Five probes complete
one cycle and three more shifts. Warm all probes in the same order used for timing. For reads repeat
the actual request. For inserts warm the staged lookup. For updates warm the full product lookup. A
warmup pass controls the number of intervening calls, without guaranteeing cache residency.

Checkpoint the loaded baseline before read timing. Stop it after reads. Run all writes once on one
discarded clone. This can warm filesystem caches. For each subsequent write workload and trial start
a fresh copy of the stopped baseline. The eight layouts share that server and its WAL. Each
statement commits individually. Staged inserts include conversion, subtype inserts and index
maintenance. They exclude upload and generation. Verify all modified documents against independently
transformed source values, distinguishing JSON types. Record WAL position differences and product
table inserts, updates, HOT updates and new-page updates for each block. WAL includes any concurrent
server work and full-page images. Product counters exclude subtype and TOAST tables.

## Client clock and evidence

Collect Python garbage before warmup and disable cyclic collection through each timed block. Measure
monotonic nanoseconds immediately around unprepared execute and complete fetch, including binding,
planning, local transfer, driver conversion and commit where applicable. Exclude validation and file
output. The first gap starts after warmup. Subsequent gaps start at the preceding return. Check
returned counts and IDs and hash timed document text against the source after the block. Filter
membership checks use ordered IDs outside timing. Brand, category and warranty pass a JSON
parameter. Plain and GIN use containment, others scalar comparisons. Price uses integer cents
everywhere.

Each diagnostic family below runs on a separate clone after core timings. Collect verbose analyzed
plans with buffers and WAL on each filter probe and the first probe for other workloads. Replay the
opposite operator on plain, GIN and expression layouts for three facets. Roll back each plan
transaction. Plan replays can alter caches and leave physical changes. They show possible execution
paths outside the timed blocks. Bind plan filenames, SQL, parameters and hashes to the run. Verify
settings, schedules, inventories, checks, plans and recomputed summaries before rendering. Matched
comparisons require different IDs and sample streams with common inputs.

## Diagnostic studies

- **Pauses.** For point and brand on plain, GIN, relational with joins, hybrid and generated, rotate
  three conditions six times. Collect garbage before warmup, move it between warmup and timing, or
  collect before warmup and sleep 3 ms after it. Use two consecutive measured cycles of ten point
  probes or the brand trace. Compare first-call gaps and later positions. Sleep duration and
  scheduling can vary.
- **Queries.** Shuffle within each phase. Check results, warm once, measure three cycles and replay
  the first plan. Cross full lookups including category-directed subtype access with forced generic
  prepared and unprepared custom plans. Project ID, title and price. Fetch up to 20 results by ID
  for the first selected brand. Count that brand, brand 1 and absent brand 4097, including alternate
  operators. Compare apparel warranties of 12 and 60 months. Time alternate operators for apparel
  warranties and two category sizes. Compare 100 and 2,500 cent price windows starting at 5,000
  cents. Test electronics USB-C before and after building connector indexes. Record build time and
  size.
- **Coverage.** Add a brand expression index to the generated layout and compare both predicates on
  the same heap with integer parameters, with index-only scans enabled and discouraged. Repeat after
  rewriting every hundredth row and after vacuum with analyze. Record visibility when available.
  Other plan choices may change.
- **Write controls.** Change stock on the ordinary update IDs. Cross the same insert IDs with 96 and
  5,120 byte descriptions in empty document tables with and without GIN. Use the first 8,192
  products for hybrid fill factors 80 and 100 and for expression versus generated with only primary
  and brand indexes. Check matched ordinary review updates, space and WAL. The compact subset and
  single passes limit generalization.
- **Mixed clients.** Each shuffled group of 20 calls contains eight full reads from a reserved pool
  of 1,024 IDs, two ordered five-ID reads, five review increments to one shared row and five random
  increments. Keep the data across the entire burst. Verify final increments and response
  identities. Record failures, throughput, completion quartiles, latency tails, table counters, WAL,
  GIN pending samples when available and explicit cleanup and vacuum time. Replay a brand count
  after load, after explicit GIN cleanup where applicable and after vacuum.
- **Arrival policy.** Four closed-loop clients each issue 12,000 calls. Artificially lower the
  worker GIN pending-list limit to 512 KiB. Separately enable autovacuum and use two staggered
  clients each issuing 2,000 calls at 2,000 aggregate scheduled arrivals per second with the usual 4
  MiB limit. Keep late work and report start lag and scheduled-to-finish latency. Compare the
  observed counters with the configuration. These short bursts vary several factors together and
  cannot establish sustained throughput, vacuum equilibrium or a production service level.

Smoke shortens the diagnostic cycles, traces, subsets and client streams. Published measurements use
full mode. The [runner](run.py), [controls](controls.py), [write studies](extras.py) and
[client streams](service.py) specify exact operations.
