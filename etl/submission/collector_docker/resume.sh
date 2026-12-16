#!/bin/sh
# Run from the assignment directory. No arguments means the normal config.
set -eu
cd "$(dirname "$0")"
project=$(python3 -c 'import json; print(json.load(open("config/collector.json"))["assignment_id"])')
docker compose -p "$project" stop collector
docker compose -p "$project" run --rm --no-deps collector resume --config /app/config/collector.json
docker compose -p "$project" up -d --no-deps collector
docker compose -p "$project" ps -a collector
printf '\nBatch restarted. Logs: docker compose -p %s logs -f --tail 30 collector\n' "$project"
