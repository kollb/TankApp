#!/usr/bin/env bash
# Set TankApp's existing InfluxDB bucket retention (default: 180 days).
# Run on the NAS host; this updates the live bucket immediately. InfluxDB then
# expires data outside the retention window automatically.
set -euo pipefail

CONTAINER="${TANKAPP_INFLUX_CONTAINER:-}"
ORG="${TANKAPP_INFLUX_ORG:-gtwrlab}"
BUCKET="${TANKAPP_INFLUX_BUCKET:-tankapp}"
RETENTION="${TANKAPP_INFLUX_RETENTION:-4320h}"

usage() {
  echo "Usage: $0 [retention] [org] [bucket] [container]" >&2
  echo "Defaults: 4320h (180 days), gtwrlab, tankapp, tankapp-influxdb" >&2
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi
[[ $# -le 4 ]] || { usage; exit 2; }
RETENTION="${1:-$RETENTION}"
ORG="${2:-$ORG}"
BUCKET="${3:-$BUCKET}"
CONTAINER="${4:-$CONTAINER}"

if [[ ! "$RETENTION" =~ ^[0-9]+h$ ]] || (( ${RETENTION%h} < 1 )); then
  echo "Retention must be a positive number of hours, e.g. 4320h." >&2
  exit 2
fi

command -v docker >/dev/null || { echo "docker not found; run this on the NAS host." >&2; exit 1; }
if [[ -n "$CONTAINER" ]]; then
  docker inspect "$CONTAINER" >/dev/null 2>&1 || { echo "Container '$CONTAINER' not found." >&2; exit 1; }
else
  # Support both known deployment names, but never guess if both are running:
  # the configured TankApp bucket might exist in only one of them.
  found=()
  for candidate in tankapp-influxdb Influxdb; do
    if docker inspect "$candidate" >/dev/null 2>&1; then
      found+=("$candidate")
    fi
  done
  if (( ${#found[@]} == 1 )); then
    CONTAINER="${found[0]}"
  elif (( ${#found[@]} > 1 )); then
    echo "Both tankapp-influxdb and Influxdb are running. Set TANKAPP_INFLUX_CONTAINER to the one serving the configured URL." >&2
    exit 1
  else
    echo "No InfluxDB container found (tried tankapp-influxdb and Influxdb). Set TANKAPP_INFLUX_CONTAINER if it has another name." >&2
    exit 1
  fi
fi

echo "Updating InfluxDB bucket '$BUCKET' in org '$ORG' to retention $RETENTION (container: $CONTAINER)..."
# `influx bucket update` accepts a bucket ID, not an org. Resolve the ID with
# the org-scoped list command first (the CLI's JSON mode is stable across versions).
bucket_json="$(docker exec "$CONTAINER" influx bucket list --org "$ORG" --name "$BUCKET" --json)"
bucket_id="$(python3 -c 'import json, sys; rows=json.load(sys.stdin); matches=[row for row in rows if row.get("name")==sys.argv[1]]; print(matches[0]["id"] if len(matches)==1 else "")' "$BUCKET" <<<"$bucket_json")"
if [[ -z "$bucket_id" ]]; then
  echo "Expected exactly one bucket named '$BUCKET' in org '$ORG'; refusing to update." >&2
  exit 1
fi
docker exec "$CONTAINER" influx bucket update --id "$bucket_id" --retention "$RETENTION"

# Retention schedules expiry; it does not guarantee that existing expired
# points disappear during this invocation. Explicitly delete them now as well.
hours="${RETENTION%h}"
cutoff="$(date -u -d "$hours hours ago" '+%Y-%m-%dT%H:%M:%SZ')"
echo "Deleting existing points older than $cutoff from bucket '$BUCKET'..."
docker exec "$CONTAINER" influx delete \
  --org "$ORG" --bucket "$BUCKET" \
  --start 1970-01-01T00:00:00Z --stop "$cutoff"
echo "Done. Retention is active and currently expired points were submitted for deletion."
