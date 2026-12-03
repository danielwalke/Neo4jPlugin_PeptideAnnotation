#!/bin/bash
# Loads /dumps/neo4j.dump into the 'neo4j' database on first start only,
# then hands over to the stock Neo4j entrypoint.
set -euo pipefail

MARKER=/data/.dump_loaded
if [ ! -f "$MARKER" ]; then
  if [ ! -f /dumps/neo4j.dump ]; then
    echo "ERROR: /dumps/neo4j.dump not found (check KG_DUMP_FILE in .env)" >&2
    exit 1
  fi
  echo ">> Loading dump into database 'neo4j' ..."
  neo4j-admin database load neo4j --from-path=/dumps --overwrite-destination=true
  touch "$MARKER"
  echo ">> Dump loaded."
else
  echo ">> Dump already loaded (remove the volume to reload)."
fi

exec /startup/docker-entrypoint.sh neo4j  # oficial Neo4j entrypoint, so it is not a command in my directory
