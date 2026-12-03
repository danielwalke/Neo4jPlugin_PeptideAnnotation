#!/bin/bash
# STEP 3: load the CSVs of step 2 into the running KG (writes to neo4j_data through the live server).
#   input : $PIPELINE_WORK_DIR/out (must be the dir mounted as Neo4j's import dir)   output: Peptide nodes + HAS_PEPTIDE edges
# Resumable. Env: PARALLEL (concurrent edge files, default 4).
set -euo pipefail
source "$(dirname "$0")/../common.sh"
cd "$ROOT"
[ -f "$PIPELINE_WORK_DIR/plan.json" ] && [ -d "$PIPELINE_WORK_DIR/out/nodes" ] || { echo "ERROR: run step 2 first" >&2; exit 1; }
[ "$(docker inspect -f '{{.State.Health.Status}}' kg_neo4j 2>/dev/null)" = healthy ] || { echo "ERROR: kg_neo4j not healthy (run ./start_neo4j.sh)" >&2; exit 1; }
docker exec kg_neo4j test -d /csv_import/nodes || { echo "ERROR: $PIPELINE_WORK_DIR/out is not mounted as Neo4j import dir; run ./start_neo4j.sh" >&2; exit 1; }
pipeline load-nodes
pipeline create-index
pipeline load-edges --parallel "${PARALLEL:-4}"
pipeline verify
echo "STEP 3 done"
