# Shared settings, sourced by the step scripts. Values come from ./.env (override by exporting before calling).
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set -a; [ -f "$ROOT/.env" ] && . "$ROOT/.env"; set +a
export PIPELINE_WORK_DIR="${PIPELINE_WORK_DIR:-$ROOT/work}"
export NEO4J_HTTP_URL="${NEO4J_HTTP_URL:-http://localhost:8054}"          # host port of the neo4j service (HTTP)
export CYPHER_SHELL_CMD="${CYPHER_SHELL_CMD:-docker exec -i kg_neo4j cypher-shell}"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"                      # the peptide_pipeline package (stdlib only)
case "$(readlink -f "$PIPELINE_WORK_DIR")" in
  /mnt/vdb/*) ;;
  *) echo "ERROR: PIPELINE_WORK_DIR=$PIPELINE_WORK_DIR is not on /mnt/vdb" >&2; exit 1 ;;
esac
mkdir -p "$PIPELINE_WORK_DIR"
pipeline() { python3 -m peptide_pipeline ${PIPELINE_ARGS:-} "$@"; }
