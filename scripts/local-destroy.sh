#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" == "--purge" ]]; then
  echo 'Removing containers AND all local PostgreSQL/Elasticsearch data.'
  docker compose -f compose.yaml down --volumes --remove-orphans
else
  docker compose -f compose.yaml down --remove-orphans
  echo 'Database preserved. Use --purge to delete all local data.'
fi
