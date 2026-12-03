# Protein → Peptide digestion pipeline (MicrobiomeKG)

Digests the `sequence` of every `(:Protein)` node of the knowledge graph with trypsin and writes the
result back as `(:Peptide {sequence, length})` nodes connected by `(:Protein)-[:HAS_PEPTIDE]->(:Peptide)`.
Python **standard library only** (no pip packages), everything lives under this directory.

```
.env                      KG_DUMP_FILE, NEO4J_AUTH, KG_DATA_DIR, PIPELINE_WORK_DIR (all on /mnt/vdb)
common.sh                 shared settings of the step scripts (refuses a work dir outside /mnt/vdb)
start_neo4j.sh            STEP 1: start neo4j from the dump and wait until healthy
01_neo4j/                 docker-compose.yml (neo4j + healthcheck only, ports 8054/8057), load-dump-and-start.sh
02_digest/digest_proteins.sh            STEP 2: plan + digest + group -> CSV files
03_upload/upload_digested_proteins.sh   STEP 3: load-nodes + create-index + load-edges + verify
peptide_pipeline/
  digest.py               tryptic digestion (port of the Java MpaDigester, same rules)
  neo4j_http.py           tiny HTTP Query-API client (reads)
  stages.py               plan | digest | group | load-nodes | create-index | load-edges | verify
  config.py               defaults (buckets, chunk size, workers, ...)
tests/test_digest.py      Java self-test cases ported + local end-to-end test of dedup
work/                     all intermediate data (git-ignored): parts/ out/ state/ plan.json
```

## KG facts the pipeline relies on (checked 2026-11-06)

| | |
|---|---|
| `Protein` nodes | 155.2 M, of which ~149.8 M have `sequence` (ids like `UniProtKB:Q0HYX5`) |
| Index on `Protein.id` | RANGE index + unique constraint `protein_id` (used for paging and for the edge lookups) |
| Existing `Peptide` label | none |

## Digestion rules (identical to the Java reference)

Trypsin, fully specific: cleave after `K`/`R` unless followed by `P` (`(?<=[KR])(?!P)`); case-sensitive;
missed cleavages 0..2 (joins of consecutive fragments); keep `7 <= length <= 30`, no mass filter;
no N-terminal Met clipping; I/L not merged; non-standard letters untouched; peptides de-duplicated per
protein. Defaults 2 / 7 / 30 are overridable (`--missed --min-len --max-len`). One deliberate
difference: Python's `re.split` keeps a trailing empty string when the sequence ends in K/R (Java drops
it), so empty fragments are filtered. The join loop stops as soon as a join exceeds `max_len`
(longer joins would be rejected anyway), producing exactly the same set.

## Pipeline

```
Neo4j ──HTTP pages──► digest (8 procs) ──► parts/bNNN/cCCCCCC.tsv ──► group ──► out/nodes + out/edges
                         route pair by crc32(peptide) % 256             │
                                                                         ▼ LOAD CSV (cypher-shell)
                                         load-nodes → create-index → load-edges → verify
```

1. **plan** – walks the `Protein.id` index with `SKIP` to cut the id space into ranges of ~250 000
   proteins (`plan.json`). A chunk is the unit of parallel work and of resume.
2. **digest** – each worker takes a chunk, pages through its id range (`id > lo AND id <= hi ORDER BY id`,
   5 000 proteins per request), digests each protein and appends one line `peptide<TAB>protein_id` to one
   of 256 in-memory buffers chosen by `crc32(peptide) % 256`. At the end of the chunk each non-empty
   buffer is written atomically to `parts/bNNN/cCCCCCC.tsv`, then a `.done` marker is written.
3. **group** – each bucket is processed alone (see below) and produces `out/nodes/bNNN.tsv` (distinct
   peptides, sorted) and `out/edges/bNNN_pKKK.tsv` (edge lists of ≤ ~5 M rows).
4. **load-nodes** → **create-index** → **load-edges** → **verify** – Cypher `LOAD CSV` through
   `cypher-shell` (default `docker exec -i kg_neo4j cypher-shell`, override with `CYPHER_SHELL_CMD`).
   `out/` is mounted into the Neo4j container as its import directory (`01_neo4j/docker-compose.yml`).

## How duplicates are handled (the important part)

There are three kinds of duplicates, each handled at a different place and none needs a global hashmap:

| Duplicate | Handled by |
|---|---|
| Same peptide twice **inside one protein** | `digest_tryptic` returns a `set` |
| Same peptide in **many proteins** (the real problem) | hash partitioning + per-bucket set, below |
| Same `(peptide, protein)` edge twice | impossible by construction (chunks cover disjoint protein ranges and are processed exactly once); on re-runs the `.done` markers and atomic file writes keep it that way |

**Hash partitioning.** Every `(peptide, protein)` pair is sent to bucket `crc32(peptide) % N`
(N = 256). The same sequence always has the same hash (`crc32` is stable across processes and runs;
Python's `hash()` is salted per process and is deliberately **not** used), so *all* occurrences of one
peptide – from any protein, any chunk, any worker – end up in the same bucket and in no other. A bucket
can therefore be de-duplicated completely on its own: `group` reads its part files, collects the distinct
peptide strings in a `set`, writes them as nodes and streams the pairs through unchanged as edges. The
peptide space is split into 256 independent problems of ~1/256 of the size. `group` also asserts that
every distinct peptide of bucket *b* really hashes to *b*, so a mix-up cannot go unnoticed.

Result: **one `Peptide` node per distinct sequence, one `HAS_PEPTIDE` edge per protein containing it**
(a peptide shared by 1 000 proteins has 1 node and 1 000 edges).

Because buckets are disjoint, the node files never overlap, so nodes can be loaded with plain `CREATE`
(no `MERGE`). The final safety net is the unique constraint (see Indexing): if any duplicate had slipped
through, building the constraint would fail instead of silently accepting it.

Measured on the first 808 072 proteins (ids `A0A000…`): 52.97 M pairs → 43.02 M distinct peptides
(1.23 proteins per peptide). That is a 0.5 % slice; the ratio grows with the number of proteins because
TrEMBL is very redundant, so the full-run reduction will be higher.

I/L: peptides that differ only by I↔L are distinct nodes (as in the Java code). If they should be merged,
normalise the peptide *before* hashing in `process_chunk` – otherwise the two spellings land in different
buckets.

## Memory usage

Nothing proportional to the 150 M proteins or the billions of peptides is ever held in RAM.

| Stage | Per worker | Notes |
|---|---|---|
| digest | ~ chunk buffers: 250 000 proteins × ~60 pairs × ~36 B ≈ **0.5–1 GB** | 256 `bytearray`s, flushed at chunk end. Lower `--chunk-proteins` to reduce. |
| group | the set of distinct peptides of **one bucket**: ~(distinct peptides / 256) × ~90 B ≈ **1–3 GB** at full scale | Edges are streamed file→file, never in memory. Use `--buckets 512` to halve it. |
| load | cypher-shell is tiny; Neo4j itself streams `LOAD CSV` in transactions of 20–50 k rows | The Neo4j heap/page cache are the limit, not the pipeline. |

With 8 workers: digest ≈ 4–8 GB, group ≈ 8–24 GB (estimates; the machine has ~38 GB free next to the other
processes, so lower `--workers` if other jobs are running). A single in-memory
`{peptide: [proteins]}` dict would need several hundred GB and is exactly what this design avoids.

Disk is the trade-off (all on `/mnt/vdb`, the 40 GB root disk is not touched): `parts/` ≈ 36 B per pair,
`out/` ≈ 51 B per pair (measured on the sample: 1.9 GB and 2.7 GB for 53 M pairs). `parts/` can be deleted
once `group` is complete.

## Indexing

* Reading proteins uses the existing `Protein.id` range index (ordered keyset paging, no sort, no SKIP
  except in `plan`).
* **`create-index` runs after the bulk node load**, not before:
  ```cypher
  CREATE CONSTRAINT peptide_sequence IF NOT EXISTS FOR (p:Peptide) REQUIRE p.sequence IS UNIQUE;
  CREATE RANGE INDEX peptide_length IF NOT EXISTS FOR (p:Peptide) ON (p.length);
  ```
  Building an index over finished data is one sequential pass; maintaining a unique index during
  billions of random-order `CREATE`s is far slower. The stage polls `SHOW INDEXES` until both are `ONLINE`
  and aborts if the state is `FAILED` (= duplicates).
* `load-edges` refuses to start until the index is online, because each edge does
  `MATCH (q:Peptide {sequence: row.peptide})` – without the index that is a scan over all peptides per
  row (months). With it, it is a unique-index seek. `Protein` is matched on its existing unique `id` index.
* After loading, `Peptide.sequence` lookups (`MATCH (q:Peptide {sequence:$s})<-[:HAS_PEPTIDE]-(p)`) are index
  seeks; `verify` times one. Queries by length use `peptide_length`.

## Resume / safety

* Every stage writes results to `*.tmp` and renames, then writes a `state/<stage>/<unit>.done` marker. Re-running a
  stage skips finished units; leftovers of an interrupted digest chunk are deleted first.
* An interrupted **edge** file is re-run with `MERGE` instead of `CREATE` (no duplicate edges).
* An interrupted **node** file cannot be resumed safely (no index yet to `MERGE` on): `load-nodes` stops and
  tells you to run `reset-nodes`, which deletes all `Peptide` nodes and clears the markers.
* `verify` compares node / edge counts with the totals recorded by `group`.

## Usage

Three independent steps; each reads the output of the previous one from disk and is resumable (re-run the same
command after an interruption). All outputs are written under `PIPELINE_WORK_DIR`
(`/mnt/vdb/benja/Use_Case_MicrobiomeKG/FASTA_Peptide_Digestion/work`, set in `.env`); the Neo4j store is in `neo4j_data/`.

```bash
cd /mnt/vdb/benja/Use_Case_MicrobiomeKG/FASTA_Peptide_Digestion
python3 -m unittest discover -s tests                      # tests

# optional sample run (1M proteins, separate work dir; reads the KG only)
PIPELINE_WORK_DIR=$PWD/work_sample MAX_PROTEINS=1000000 ./02_digest/digest_proteins.sh

# STEP 1 - Neo4j from the dump (first start imports it; later starts reuse neo4j_data/). Waits until healthy.
./start_neo4j.sh

# STEP 2 - read all Proteins with a sequence (HTTP, http://localhost:8054), digest, write TSVs to work/out/
nohup ./02_digest/digest_proteins.sh > work/digest.log 2>&1 &
tail -f work/digest.log                 # progress counter: % of 149,810,139 proteins, rate, ETA

# STEP 3 - load work/out into the live KG (writes into neo4j_data through the running server)
nohup ./03_upload/upload_digested_proteins.sh > work/upload.log 2>&1 &
tail -f work/upload.log
```

| Step | Input | Output | Needs |
|---|---|---|---|
| 1 `start_neo4j.sh` | `KG_DUMP_FILE` | live Neo4j, store in `neo4j_data/` | Docker |
| 2 `digest_proteins.sh` | KG over HTTP (`NEO4J_HTTP_URL`) | `work/plan.json`, `work/state/`, `work/out/{nodes,edges}/*.tsv` | Python 3 only |
| 3 `upload_digested_proteins.sh` | `work/out/` | `Peptide` nodes, `HAS_PEPTIDE` edges | running healthy `kg_neo4j`, `docker exec` access |

Settings (environment variables, or `.env`):
* Step 2: `PIPELINE_ARGS` (default `--workers 8`; also `--buckets --chunk-proteins --page-size --missed --min-len
  --max-len`), `MAX_PROTEINS` (plan only the first N proteins), `NEO4J_HTTP_URL` (default `http://localhost:8054`).
* Step 3: `PARALLEL` (concurrent edge files, default 4), `CYPHER_SHELL_CMD` (default `docker exec -i kg_neo4j cypher-shell`).
* Both: `NEO4J_AUTH`, `PIPELINE_WORK_DIR`. The planned parameters are stored in `plan.json` and reused by all later stages.

Notes:
* Step 3 uses `docker exec`, so it does not depend on the published ports; only `verify` and step 2 use HTTP on 8054.
  If you change the port mapping, set `NEO4J_HTTP_URL`.
* The container must have `work/out` mounted as its import dir (`/csv_import`, via `NEO4J_server_directories_import`). If `kg_neo4j` was created by an older compose file,
  re-run `./start_neo4j.sh` (recreates the container; data in `neo4j_data/` is kept and the dump is **not** re-imported
  because of `neo4j_data/data/.dump_loaded`). Step 3 checks this and stops with a message.
* Step 3 modifies the live database in place. To roll back: `python3 -m peptide_pipeline reset-nodes` (deletes all
  `Peptide` nodes) or stop Neo4j, delete `neo4j_data/data` and re-import the dump. Take a copy of `neo4j_data/data`
  first if you need a safe rollback. Never run `docker compose down -v` / delete `neo4j_data` unless you want that.
* Single stages can still be run directly: `PYTHONPATH=. python3 -m peptide_pipeline [--work-dir D] <plan|digest|group|stats|load-nodes|reset-nodes|create-index|load-edges|verify>`.

## Measured / validated so far

* 14 unit tests pass (Java self-test cases + a local plan→digest→group test checking that a peptide shared by
  3 proteins becomes 1 node with 3 edges and that no edge is duplicated).
* Sample (808 072 proteins, 8 workers): digest at ~10 700 proteins/s overall, group 9 s.
  Extrapolated full digest: ~4 h (cold disk cache; reading from Neo4j is the bottleneck).
* Peptides per protein (30 000 proteins spread over the id space, mean length 315 aa):
  2 missed cleavages 7–30 aa: **56**; 1 missed: 36.6; 0 missed: 14.6.
  Full run with defaults ⇒ **~8–10 billion edges**.
* The load Cypher was syntax-checked with `EXPLAIN` against the running server, but **not executed** (it would write
  to the KG). A real small-scale load has not been run yet.

## Expect the load to dominate

At ~8–10 billion relationships the Cypher load (typically tens of thousands of edges/s) is measured in
weeks, and Neo4j will grow by well over a terabyte (/mnt/vdb has ~2.5 TB free). Digest and group take hours;
the load does not. To reduce it, change the parameters *before* `plan`/`digest`: `--missed 1` (≈ −35 %),
`--missed 0` (≈ −75 %), a narrower length range, or restrict the protein set (e.g. reviewed / microbial only –
needs a one-line change of the filter in `PAGE_Q`).
