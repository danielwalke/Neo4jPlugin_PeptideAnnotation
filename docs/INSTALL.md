# Installation & integration

How to install `peptide-lookup` into a Neo4j instance (Docker or bare metal) and verify it.

## 0. What you need

| requirement | notes |
|---|---|
| Neo4j **2026.08.x** (tested 2026.08.1 community, Java 25 in the image) | built against `org.neo4j:neo4j:2026.08.1`; other versions: change `neo4j.version` in `pom.xml` and rebuild |
| JDK ≥ 21 + Maven | only to build the jar (`javac` is *not* in the stock JRE – the Neo4j image ships a JDK you can reuse, see below) |
| Python ≥ 3.8, `sort` (GNU coreutils) | only to build the index |
| disk | ~350 GB for the index + ~360 GB temporary during the build (full 10.2 B-row set) |
| graph schema | `(:Protein {id: 'UniProtKB:ACC', reviewed: boolean, name})` plus the annotation edges: `ANNOTATED_WITH→GOTerm`, `HAS_INTERPRO→InterProEntry`, `HAS_EC→Enzyme`, `MEMBER_OF→CazyFamily / KeggOrthology / EggNOGGroup`, `GOTerm-[:IS_A]->GOTerm`. An index on `Protein.id` is required for speed. Peptides are **not** stored in Neo4j. |
| input for the index | TSVs `edges/*.tsv` with header `peptide<TAB>protein_id` (`UniProtKB:ACC`) |

## 1. Build the jar

```bash
git clone <your-repo-url> peptide-lookup && cd peptide-lookup
mvn -B package                       # -> target/peptide-lookup-1.0.0.jar (SQLite JDBC shaded in, ~14 MB)
```

No local JDK? Reuse the one inside the Neo4j image:

```bash
docker cp <neo4j-container>:/opt/java/openjdk ./jdk && JAVA_HOME=$PWD/jdk mvn -B package
```

## 2. Build the SQLite peptide index (once)

```bash
python3 scripts/build_index.py \
  --edges /path/to/work/out/edges \
  --out   /data/peptide_db \
  --tmp   /data/peptide_tmp \
  --workers 12                       # add --limit-files 4 for a quick smoke test
```

* Stage 1 routes every edge to one of 256 shards (`crc32(peptide_with_I→L) % 256`), stage 2 sorts and bulk-loads
  each shard into `pep_000.sqlite … pep_255.sqlite` (`WITHOUT ROWID`, primary key `(seq, acc)`).
* Reference run: 10.2 B edges, 12 workers → 64 min, 347 GB.
* `--tmp` is deleted shard by shard; it must be on a disk with enough free space.
* The index is read-only afterwards. To update it, build into a new directory and swap the mount.

### 2b. …or generate the peptides from the KG first (no pre-made TSVs)

If you do not have the `edges/*.tsv`, produce the digest straight from a running KG and build the index in one go:

```bash
NEO4J_HTTP_URL=http://<kg-host>:<http-port> WORK_DIR=/data/peptide_work INDEX_DIR=/data/peptide_db \
TMP_DIR=/data/peptide_tmp WORKERS=12 ./scripts/build_from_kg.sh
```
It runs the digestion pipeline in `generator/` (reads `Protein.id` / `Protein.sequence` over the HTTP Query API; add `NEO4J_AUTH=user/password` if
your KG needs it), then `build_index.py --input parts` and a spot-check. See the README section *Reproducing everything from the KG*.
Pure-Python (stdlib only); `python3 -m unittest discover -s tests` checks it offline.

## 3. Install into Neo4j

The plugin needs three things inside the Neo4j process' view:

| what | where (container paths) | how it is found |
|---|---|---|
| the jar | `/var/lib/neo4j/plugins/peptide-lookup-1.0.0.jar` | Neo4j loads every jar in `plugins/` at start |
| the index directory | `/var/lib/neo4j/peptide_db` (read-only is fine) | env `PEPTIDE_DB_DIR` (default `$NEO4J_HOME/peptide_db`) |
| CSV input directory | `/var/lib/neo4j/import` | env `PEPTIDE_IMPORT_DIR` (default `$NEO4J_HOME/import`); files outside are rejected |

### 3a. Docker – new container

See `docker-compose.example.yml`, or:

```bash
docker run -d --name kg --user 1000:1000 -p 8044:7474 -p 8047:7687 \
  -v /path/neo4j/data:/data -v /path/neo4j/logs:/logs \
  -v $PWD/target/peptide-lookup-1.0.0.jar:/var/lib/neo4j/plugins/peptide-lookup-1.0.0.jar:ro \
  -v /data/peptide_db:/var/lib/neo4j/peptide_db:ro \
  -v /data/peptide_import:/var/lib/neo4j/import \
  -e PEPTIDE_DB_DIR=/var/lib/neo4j/peptide_db \
  -e NEO4J_AUTH=none \
  neo4j:2026.08.1-community
```

### 3b. Docker – existing container (what was done for `kg_8044`)

Bind mounts cannot be added to a running container, so recreate it **from a commit of itself**. That keeps edits
made inside the container (e.g. a modified `neo4j.conf`); the database itself lives in the `/data` bind mount and
is untouched.

```bash
docker commit kg_8044 kg_8044_backup:$(date +%F)          # keeps conf + serves as rollback image
docker stop -t 600 kg_8044 && docker rename kg_8044 kg_8044_old
docker inspect kg_8044_old --format '{{json .HostConfig.PortBindings}} {{json .Mounts}} {{json .Config.Env}}'   # copy these
docker run -d --name kg_8044 --user 1000:1000 <same -p and -v/-e as before> \
  -v $PWD/target/peptide-lookup-1.0.0.jar:/var/lib/neo4j/plugins/peptide-lookup-1.0.0.jar:ro \
  -v /data/peptide_db:/var/lib/neo4j/peptide_db:ro \
  -v /data/peptide_import:/var/lib/neo4j/import \
  -e PEPTIDE_DB_DIR=/var/lib/neo4j/peptide_db \
  kg_8044_backup:$(date +%F) neo4j
```

Rollback: `docker rm -f kg_8044 && docker rename kg_8044_old kg_8044 && docker start kg_8044`.

### 3c. Bare-metal / systemd Neo4j

```bash
cp target/peptide-lookup-1.0.0.jar $NEO4J_HOME/plugins/
export PEPTIDE_DB_DIR=/data/peptide_db PEPTIDE_IMPORT_DIR=$NEO4J_HOME/import   # must be in the Neo4j *process* environment
neo4j restart                         # systemd: add Environment=PEPTIDE_DB_DIR=... to the unit (systemctl edit neo4j)
```

### 3d. Recommended settings (`neo4j.conf`)

```properties
# Protein nodes + relationship store are read for every hit; give them cache.
# kg_8044: 4.8 GB nodes + 19 GB relationships -> 40G
server.memory.pagecache.size=40G
# Only needed if your instance restricts procedures; otherwise the default allows peptide.*
# dbms.security.procedures.allowlist=peptide.*,apoc.*
```
Page cache only speeds up repeated access; the first touch of a protein is a disk read (~2–2.5 ms).

## 4. Verify

```bash
# procedures registered?
docker exec kg_8044 cypher-shell --format plain \
  "SHOW PROCEDURES YIELD name WHERE name STARTS WITH 'peptide' RETURN name"
# → peptide.annotate, peptide.annotateCsv, peptide.lookup, peptide.lookupCsv, peptide.lookupList

# function + index reachable?
docker exec kg_8044 cypher-shell --format plain "RETURN peptide.normalize('lnvnefiek')"        # LNVNEFLEK
docker exec kg_8044 cypher-shell --format plain \
  "CALL peptide.lookup('TGLSDTDTDNER') YIELD protein_id, reviewed RETURN protein_id, reviewed"  # 4 proteins incl. UniProtKB:P35164

# everything
./scripts/run_examples.sh        # env: CONTAINER=kg_8044, PEPTIDE_IMPORT_HOST=<host path mounted at /var/lib/neo4j/import>
```
(The example peptides are specific to the kg_8044 data; with a different graph/index pick peptides from your own edges.)

## 5. Use it from your own code

```python
from neo4j import GraphDatabase          # pip install neo4j
drv = GraphDatabase.driver("bolt://localhost:8047")      # NEO4J_AUTH=none on kg_8044
with drv.session() as s:
    rows = s.run("CALL peptide.annotate($p, {thresholds:[0.8]}) "
                 "YIELD mode, annotation_type, annotation_id, support RETURN *", p="TGLSDTDTDNER")
    for r in rows: print(r["mode"], r["annotation_id"], r["support"])
```
CSV procedures read server-side from the import directory: copy the file there first (it is *not* uploaded over bolt).

## 6. Troubleshooting

| symptom | cause / fix |
|---|---|
| `Unknown procedure peptide.lookup` | jar not in `plugins/`, wrong Neo4j version, or the container was not restarted; check `docker logs <c> \| grep -i peptide` and `ls /var/lib/neo4j/plugins` |
| `Peptide index shard missing: …/pep_NNN.sqlite` | index dir not mounted / `PEPTIDE_DB_DIR` not set in the *Neo4j process*; the build was incomplete (expect 256 files) |
| `Cannot read 'x.tsv' in /var/lib/neo4j/import` | file is not inside the import dir (or not readable by uid 1000); paths with `..` are rejected |
| `Column 'x' not in header [...]` | pass `{column: 'your_header'}`; auto-detect knows `peptide, sequence, stripped_sequence, peptide_sequence, stripped_peptide, seq` |
| every row `protein_id = null` | peptide not in the index; remember only digested peptides from the source FASTA are indexed. Check with `RETURN peptide.normalize('<seq>')` |
| `in_graph = false` / `reviewed = null` | accession exists in the index but not as `Protein {id:'UniProtKB:ACC'}` in the graph |
| first call on a new list is slow | cold Neo4j reads (see README, Performance) |
| `UnsatisfiedLinkError` for sqlite-jdbc | the container's `/tmp` is not writable/noexec (the driver extracts a native lib); give it a writable tmp |

## 7. Uninstall

Remove the jar mount/file and restart Neo4j; delete the index directory if no longer needed. No data in the Neo4j
database is modified by this plugin (all procedures are `Mode.READ`).
