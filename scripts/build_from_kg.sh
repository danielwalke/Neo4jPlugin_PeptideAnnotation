#!/usr/bin/env bash
# End to end: running KG  ->  digest all protein sequences  ->  sharded SQLite peptide index.
#
#   1. plan   : cut the Protein id space into chunks            (generator/, reads the KG over HTTP)
#   2. digest : trypsin digestion, pairs routed to hash buckets (generator/, resumable)
#   3. index  : sort -u + bulk-load the pairs into 256 SQLite shards, I->L normalised (scripts/build_index.py)
#   4. verify : spot-check sampled pairs against the shards
# `group` and the Neo4j load steps of the generator are NOT needed (peptides live in SQLite, not in Neo4j).
#
# Env (all optional except where noted):
#   NEO4J_HTTP_URL   HTTP endpoint of the KG that holds the Protein sequences   [http://localhost:8044]
#   NEO4J_AUTH       'none' or user/password                                     [none]
#   WORK_DIR         digest output (parts/, plan.json, state/)                   [./work]      ~360 GB for the full KG
#   INDEX_DIR        final index                                                 [./peptide_db] ~350 GB
#   TMP_DIR          scratch for the index build                                 [./peptide_tmp] ~280 GB, emptied while running
#   WORKERS          parallel workers (digest and index build)                   [8]
#   MAX_PROTEINS     only the first N proteins (sample / smoke test)             [all]
#   CHUNK_PROTEINS   proteins per chunk                                          [generator default 250000]
#   KEEP_PARTS=1     keep WORK_DIR/parts after the index is built                [delete]
# Resumable: re-run the same command after an interruption (digest skips finished chunks; the index build restarts).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export NEO4J_HTTP_URL="${NEO4J_HTTP_URL:-http://localhost:8044}"
export NEO4J_AUTH="${NEO4J_AUTH:-none}"
WORK_DIR="$(realpath -m "${WORK_DIR:-$HERE/work}")"
INDEX_DIR="$(realpath -m "${INDEX_DIR:-$HERE/peptide_db}")"
TMP_DIR="$(realpath -m "${TMP_DIR:-$HERE/peptide_tmp}")"
WORKERS="${WORKERS:-8}"
export PIPELINE_WORK_DIR="$WORK_DIR"
export PYTHONPATH="$HERE/generator${PYTHONPATH:+:$PYTHONPATH}"
GEN=(python3 -m peptide_pipeline --workers "$WORKERS" ${CHUNK_PROTEINS:+--chunk-proteins "$CHUNK_PROTEINS"})

curl -fs -o /dev/null "$NEO4J_HTTP_URL" || { echo "ERROR: KG not reachable at $NEO4J_HTTP_URL (set NEO4J_HTTP_URL)" >&2; exit 1; }
mkdir -p "$WORK_DIR" "$INDEX_DIR" "$TMP_DIR"
if ls "$INDEX_DIR"/pep_*.sqlite >/dev/null 2>&1 && [ "${FORCE:-0}" != 1 ]; then
  echo "ERROR: $INDEX_DIR already contains an index (FORCE=1 to overwrite)" >&2; exit 1
fi
echo "KG: $NEO4J_HTTP_URL | work: $WORK_DIR | index: $INDEX_DIR | tmp: $TMP_DIR | workers: $WORKERS${MAX_PROTEINS:+ | sample: $MAX_PROTEINS proteins}"

cd "$HERE/generator"
[ -f "$WORK_DIR/plan.json" ] || "${GEN[@]}" plan ${MAX_PROTEINS:+--max-proteins "$MAX_PROTEINS"}
"${GEN[@]}" digest
"${GEN[@]}" stats || true
cd "$HERE"

python3 scripts/build_index.py --input parts --edges "$WORK_DIR/parts" --out "$INDEX_DIR" --tmp "$TMP_DIR" --workers "$WORKERS"
python3 scripts/verify_index.py --input parts --source "$WORK_DIR/parts" --index "$INDEX_DIR"

if [ "${KEEP_PARTS:-0}" != 1 ]; then rm -rf "$WORK_DIR/parts"; echo "removed $WORK_DIR/parts (KEEP_PARTS=1 to keep)"; fi
echo "done: index in $INDEX_DIR. Mount it read-only at /var/lib/neo4j/peptide_db (see docs/INSTALL.md)."
