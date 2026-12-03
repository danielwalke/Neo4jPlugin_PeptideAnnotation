#!/bin/bash
# STEP 2: read every Protein with a sequence from the running KG (HTTP), digest with trypsin, write CSV/TSV files.
#   input : NEO4J_HTTP_URL (read only)         output: $PIPELINE_WORK_DIR/out/{nodes,edges}/*.tsv  (+ plan.json, state/)
# Resumable: just run it again. Env: PIPELINE_ARGS (default "--workers 8"), MAX_PROTEINS (sample run).
set -euo pipefail
source "$(dirname "$0")/../common.sh"
cd "$ROOT"
export PIPELINE_ARGS="${PIPELINE_ARGS:---workers 8}"
curl -fs -o /dev/null "$NEO4J_HTTP_URL" || { echo "ERROR: Neo4j not reachable at $NEO4J_HTTP_URL (run ./start_neo4j.sh)" >&2; exit 1; }
echo "work dir: $PIPELINE_WORK_DIR"
[ -f "$PIPELINE_WORK_DIR/plan.json" ] || pipeline plan ${MAX_PROTEINS:+--max-proteins "$MAX_PROTEINS"}
pipeline digest
pipeline group
pipeline stats
echo "STEP 2 done: CSVs in $PIPELINE_WORK_DIR/out"
