# peptide-lookup – Neo4j plugin for kg_8044

Peptide (after FASP digestion) → UniProt IDs, plus LCA re-annotation from the knowledge graph.

```
peptide ──I→L──► SQLite index (256 shards, B-tree on (seq, acc))  ──► UniProt accessions
                                                                   └─► Neo4j: Protein nodes → reviewed flag,
                                                                       GO / InterPro / EC / CAZy / KO / eggNOG → LCA
```

* **I/L:** mass spectrometry cannot tell isoleucine from leucine. Every sequence is normalised `I→L`
  (`peptide_il`) when the index is built and again at query time. One exact B-tree lookup, no 2^n expansion;
  `LNVNEFIEK` and `INVNEFLEK` return identical results. Modifications such as `M(ox)` / `[UNIMOD:4]` and any
  non-letter are stripped, input is upper-cased.
* **Why SQLite:** ~10.2 billion peptide→protein rows are too heavy to write into Neo4j. Neo4j only holds
  proteins and annotations.

## Current deployment (as of 2026-12-03)

| item | state |
|---|---|
| container | `kg_8044` (bolt `localhost:8047`, http `localhost:8044`), plugin loaded, 5 procedures + 1 function |
| index | `/mnt/vdd/daniel/peptide_db` → `/var/lib/neo4j/peptide_db` (read-only), 256 shards, 347 GB, 10,209,270,356 rows |
| CSV input dir | host `/mnt/vdd/daniel/peptide_import` → container `/var/lib/neo4j/import` |
| page cache | `server.memory.pagecache.size=40G` (was 512M) |
| rollback | `kg_8044_old` (stopped, original container) and image `kg_8044_pre_plugin:2026-12-02` |

**Install / integrate into your own Neo4j: see [docs/INSTALL.md](docs/INSTALL.md)** (build, index, Docker / bare metal, verify, troubleshooting) and `docker-compose.example.yml`.

## Quick start – run the examples now

```bash
cd /mnt/vdd/daniel/peptide_plugin
./scripts/run_examples.sh          # copies example files to the import dir, runs examples/queries.cypher
```

Example files (`examples/`, also copied to the import dir):

| file | content |
|---|---|
| `example_small.csv` | 8 peptides, comma-separated, columns `peptide,category` (control/exclusive are illustrative labels), incl. one I/L-swapped peptide and one that is not in the DB |
| `example_202_peptides.tsv` | 202 peptides, tab-separated, columns `peptide,group` (150 as-is, 50 I/L-swapped, 2 not in DB) |
| `queries.cypher` | 9 ready-to-run examples (below) |

Or by hand:

```bash
docker exec kg_8044 cypher-shell --format plain \
  "CALL peptide.lookup('TGLSDTDTDNER') YIELD protein_id, reviewed, name RETURN protein_id, reviewed, name"
```

Browser: <http://localhost:8044>. Python: bolt `bolt://localhost:8047`, no authentication.

## Procedures

All are read-only. `config` is an optional map.

### `peptide.lookup(peptide, config)` / `peptide.lookupList(peptides, config)` / `peptide.lookupCsv(file, config)`
UniProt IDs for one peptide / a list / every peptide of a CSV.

| config key | default | meaning |
|---|---|---|
| `maxProteins` | 0 (no limit) | cap on proteins per peptide |
| `column` | auto | (`lookupCsv`) peptide column; auto-detects `peptide, sequence, stripped_sequence, peptide_sequence, stripped_peptide, seq`, else the first column |

Output, one row per matched protein (a peptide without hit gives one row with `protein_id = null`, `n_proteins = 0`):

`row` (all CSV columns as a map, e.g. `row.category`; null for single/list calls), `peptide` (as given),
`peptide_il`, `protein_id` (`UniProtKB:ACC`), `accession`, `reviewed` (true = Swiss-Prot, false = TrEMBL),
`in_graph`, `name`, `n_proteins`.

### `peptide.annotate(peptide, config)` / `peptide.annotateCsv(file, config)`
LCA re-annotation of the matched proteins.

| config key | default | meaning |
|---|---|---|
| `thresholds` | `[1.0, 0.8, 0.5]` | an annotation is kept if ≥ this fraction of the matched proteins carry it (1.0 = all hits) |
| `types` | all | any of `GO, InterPro, EC, CAZy, KEGG_KO, eggNOG` |
| `propagateGo` | false | also count GO ancestors (`IS_A`), so sibling terms meet at their parent |
| `maxProteins`, `column` | as above | |

Output, one row per (mode, threshold, annotation):
`row, peptide, peptide_il, mode, threshold, n_proteins, n_not_in_graph, annotation_type, annotation_id,
annotation_name, n_support, support`.

* `mode` is always both of: **`swissprot`** (reviewed proteins only) and **`swissprot+trembl`** (all hits).
  TrEMBL annotations are not manually verified, hence the separation.
* The denominator is **all matched proteins of the mode**: unannotated hits count against an annotation.
  Consequence: a peptide hitting 1 Swiss-Prot + 3 unannotated TrEMBL proteins keeps its Swiss-Prot annotations in
  `swissprot` mode but has none in `swissprot+trembl` mode (1/4 < 50%).
* A row with `annotation_id = null` means nothing passed that threshold (explicit, so no peptide silently vanishes).

### `peptide.normalize(seq)` (function)
Returns the index key (cleaned, I→L): `RETURN peptide.normalize('tglsdtdtdner(ox)')`.

## Examples (`examples/queries.cypher`)

```cypher
// 1) one peptide
CALL peptide.lookup('TGLSDTDTDNER') YIELD peptide_il, protein_id, reviewed, name, n_proteins
RETURN peptide_il, protein_id, reviewed, name, n_proteins;

// 3) a CSV in the import dir; other columns come back in `row`
CALL peptide.lookupCsv('example_small.csv') YIELD row, peptide_il, protein_id, reviewed
RETURN row.category AS category, peptide_il, protein_id, reviewed;

// 5) LCA summary: surviving annotations per mode / threshold / type
CALL peptide.annotate('TGLSDTDTDNER') YIELD mode, threshold, n_proteins, annotation_type, annotation_id
RETURN mode, threshold, n_proteins, annotation_type, count(annotation_id) AS annotations
ORDER BY mode, threshold DESC, annotation_type;

// 6) CSV re-annotation, GO + InterPro only, 80 %
CALL peptide.annotateCsv('example_small.csv', {thresholds:[0.8], types:['GO','InterPro']})
YIELD row, peptide_il, mode, annotation_type, annotation_id, annotation_name, support
WHERE annotation_id IS NOT NULL
RETURN row.category, peptide_il, mode, annotation_type, annotation_id, annotation_name, support;
```

Save a full result to a file:

```bash
docker exec kg_8044 cypher-shell --format plain \
 "CALL peptide.annotateCsv('my_peptides.tsv') YIELD row,peptide_il,mode,threshold,n_proteins,annotation_type,annotation_id,annotation_name,support RETURN *" \
 > annotations.tsv
```
Your own CSV/TSV must be placed in `/mnt/vdd/daniel/peptide_import/` (files outside the import dir are rejected).
Delimiter (`,` `;` or tab) is auto-detected from the header line.

**Control vs. exclusive:** pass your control/exclusive column through the CSV; it is returned as `row.<column>`.
Control peptides can be compared to the annotation of their protein group; exclusive peptides (no annotation on
protein or group) are the actual re-annotation use case.

## Performance (measured 2026-12-02/03, single connection)

Numbers *exclude* ~2.2 s `cypher-shell` JVM startup unless noted.

| step | time |
|---|---|
| SQLite lookup alone (cold shards) | median 2.4 ms / peptide, p95 4.3 ms |
| single peptide, 33 proteins, cold / warm | ~0.9 s / ~0.03 s |
| `lookupCsv`, 202 peptides, warm repeat | ~0.2–1.8 s (≈ 20–50 µs per protein row) |
| `annotateCsv`, 202 peptides, warm repeat | ~0.3–2.2 s |
| **first** run of a new peptide list | **~2–2.5 ms per protein row** (e.g. 15,479 rows → 39 s; 81,108 rows → 160 s) |

The first run is dominated by Neo4j reading each Protein node from disk (SQLite is not the bottleneck). The 40 GB
page cache only helps repeated access; it did **not** reduce this first-touch cost per protein. Typical peptides
match hundreds of proteins (avg ~380 in the test set, max 4,293), so large unseen lists cost minutes.
Speed-up if needed: store `reviewed` (and name) in SQLite so `lookup*` never touches Neo4j; annotation still needs
Neo4j, or an annotation table per protein in SQLite.

## Reproducing everything from the KG (digest → index)

The peptide→protein pairs are not an independent data source: they are the **tryptic digest of the `sequence` of every
`(:Protein)` node of the KG**. `generator/` is the digestion pipeline (copied unchanged from the original
`FASTA_Peptide_Digestion` project; see `generator/IMPLEMENTATION.md`), and `scripts/build_from_kg.sh` chains it to the index:

```
running KG ──HTTP Query API──► generator: plan + digest ──► work/parts/bNNN/cNNNNNN.tsv ──► build_index.py --input parts ──► peptide_db/pep_NNN.sqlite
                              (trypsin, 2 missed cleavages, 7–30 aa)   (peptide<TAB>UniProtKB:ACC)    (I→L, sort -u, 256 shards)   └─ verify_index.py
```

```bash
NEO4J_HTTP_URL=http://localhost:8044 \
WORK_DIR=/mnt/vdd/daniel/peptide_work INDEX_DIR=/mnt/vdd/daniel/peptide_db TMP_DIR=/mnt/vdd/daniel/peptide_tmp \
WORKERS=12 ./scripts/build_from_kg.sh
# smoke test on the first 20 000 proteins:  MAX_PROTEINS=20000 CHUNK_PROTEINS=5000 ...
```

* Digestion rules (defaults, fixed in `plan.json`): trypsin, cleave after K/R unless followed by P, **0–2 missed cleavages,
  length 7–30**, no Met clipping. The index builder then maps I→L, so both spellings are one key.
* The generator's `group` stage and its Neo4j load steps (`start_neo4j.sh`, `01_neo4j/`, `03_upload/`) are **not** used here:
  peptides live in SQLite, not in the graph. They are kept in `generator/` for provenance.
* Needs the KG to be **running and reachable** (it only reads: `MATCH (p:Protein) … RETURN p.id, p.sequence`). A full run reads ~150 M sequences:
  the original generator measured ~4 h for the digest (reading from Neo4j is the bottleneck, and it competes with other users of that KG for
  page cache). Disk: `parts/` ≈ 360 GB (deleted after the build unless `KEEP_PARTS=1`), `TMP_DIR` ≈ 280 GB, index ≈ 350 GB.
* Resumable: re-run the same command; `digest` skips finished chunks (the index build restarts from the parts).
* The existing production index was built from the same generator's `out/edges` files; `build_index.py --input edges` still builds from those.
* **Tests (no KG needed):** `python3 -m unittest discover -s tests -v` runs the whole `build_from_kg.sh` against a stand-in HTTP server with
  synthetic proteins and compares the shards with an independently computed expected set; `python3 -m unittest discover -s generator/tests`
  runs the generator's digestion tests (14). **Not tested here:** the real Neo4j HTTP endpoint (the KG was down); the stand-in mimics only the two
  queries the generator uses.

## Rebuilding / maintaining

```bash
# index (64 min on 12 workers for the full set; needs ~360 GB temp + ~350 GB final)
python3 scripts/build_index.py --edges <.../work/out/edges> --out /mnt/vdd/daniel/peptide_db \
        --tmp /mnt/vdd/daniel/peptide_tmp --workers 12          # --limit-files 4 for a quick test

# plugin (JDK >= 21; container uses 25)
mvn package        # target/peptide-lookup-1.0.0.jar, SQLite JDBC shaded in
```

Container recreate (needs the mounts and `PEPTIDE_DB_DIR`), based on the committed image so the edited `neo4j.conf` is kept:

```bash
docker run -d --name kg_8044 --user 1000:1000 -p 8044:7474 -p 8047:7687 \
  -v /mnt/vdc/benjamin/microbiome_kg_data/data:/data -v /mnt/vdc/benjamin/microbiome_kg_data/logs:/logs \
  -v /mnt/vdd/daniel/peptide_plugin/target/peptide-lookup-1.0.0.jar:/var/lib/neo4j/plugins/peptide-lookup-1.0.0.jar:ro \
  -v /mnt/vdd/daniel/peptide_db:/var/lib/neo4j/peptide_db:ro \
  -v /mnt/vdd/daniel/peptide_import:/var/lib/neo4j/import \
  -e PEPTIDE_DB_DIR=/var/lib/neo4j/peptide_db  <image>  neo4j
```
Note: `pagecache.size=40G` was set inside the running container's `neo4j.conf` (survives `docker restart`,
not a recreate from a fresh image).

Env vars: `PEPTIDE_DB_DIR` (index dir, default `$NEO4J_HOME/peptide_db`), `PEPTIDE_IMPORT_DIR` (default `$NEO4J_HOME/import`).

## Layout
`src/main/java/de/isas/peptide/` – `PeptideProcedures` (API), `Peptides` (cleaning, I→L, protein resolution),
`SqliteIndex` (shard lookup, `crc32 % 256`), `Annotator` (LCA), `Csv` (reader restricted to the import dir) ·
`scripts/build_index.py`, `scripts/build_from_kg.sh`, `scripts/verify_index.py`, `scripts/run_examples.sh` · `generator/` (digestion pipeline) · `tests/` · `examples/`.
