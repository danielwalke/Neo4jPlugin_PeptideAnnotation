#!/bin/bash
# STEP 1: start Neo4j from the dump (first start loads it) and wait until it is healthy.
set -euo pipefail
cd "$(dirname "$0")/01_neo4j"
docker compose --env-file ../.env up -d neo4j
echo "waiting for health ..."
until [ "$(docker inspect -f '{{.State.Health.Status}}' kg_neo4j)" = healthy ]; do sleep 5; done
echo "kg_neo4j is healthy (HTTP :8054, Bolt :8057)"
