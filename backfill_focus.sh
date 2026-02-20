#!/usr/bin/env bash
set -euo pipefail

# Backfill OCI FOCUS exports by invoking the function for a range of DAYS_OFFSET values.
#
# Usage:
#   ./backfill_focus.sh [START_OFFSET] [END_OFFSET]
#
# Defaults:
#   START_OFFSET=30  (farthest day in the past)
#   END_OFFSET=3     (stop at the normal daily offset)
#
# Notes:
# - This script updates function config DAYS_OFFSET before each invoke.
# - It restores DAYS_OFFSET back to END_OFFSET at the end (or on exit).
# - Requires: fn CLI configured with the correct context.

APP_NAME="focus-export-app"
FN_NAME="focus-export"

START_OFFSET="${1:-30}"
END_OFFSET="${2:-3}"

if ! [[ "$START_OFFSET" =~ ^[0-9]+$ && "$END_OFFSET" =~ ^[0-9]+$ ]]; then
  echo "START_OFFSET and END_OFFSET must be integers" >&2
  exit 1
fi

if (( START_OFFSET < END_OFFSET )); then
  echo "START_OFFSET must be >= END_OFFSET" >&2
  exit 1
fi

restore() {
  echo "Restoring DAYS_OFFSET to ${END_OFFSET}"
  fn config function "${APP_NAME}" "${FN_NAME}" DAYS_OFFSET "${END_OFFSET}" >/dev/null
}
trap restore EXIT

for offset in $(seq "$START_OFFSET" -1 "$END_OFFSET"); do
  echo "Processing offset ${offset} days"
  fn config function "${APP_NAME}" "${FN_NAME}" DAYS_OFFSET "${offset}" >/dev/null

  # Invoke and show response body (compact)
  fn invoke --output json "${APP_NAME}" "${FN_NAME}" \
    | jq -r '.body' \
    | jq -c .
done
