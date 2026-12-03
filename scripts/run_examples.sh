#!/usr/bin/env bash
# Copies the example files into the import dir of kg_8044 and runs examples/queries.cypher with timing.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
IMPORT_HOST="${PEPTIDE_IMPORT_HOST:-/mnt/vdd/daniel/peptide_import}"   # bind-mounted to /var/lib/neo4j/import
CONTAINER="${CONTAINER:-kg_8044}"
cp "$HERE"/examples/example_small.csv "$HERE"/examples/example_202_peptides.tsv "$IMPORT_HOST"/
time docker exec -i "$CONTAINER" cypher-shell --format plain < "$HERE/examples/queries.cypher"
