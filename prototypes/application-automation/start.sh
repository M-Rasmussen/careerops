#!/usr/bin/env bash
# Starts the prototype for a manual test in Chrome: fictional data only, Ctrl+C stops both servers. --reset forgets earlier runs.
set -euo pipefail
cd "$(dirname "$0")"
[ -d node_modules ] || npm ci
node build.mjs
state=/tmp/careerops-automation-prototype; mkdir -p "$state"; chmod 700 "$state"
[ "${1:-}" != --reset ] || rm -f "$state/state-3.json"
id=$(node -p 'require("./tests/ids.mjs").EXTENSION_ID')
trap 'kill $(jobs -p) 2>/dev/null || true' EXIT
python3 -B forms/forms.py 8412 dist & python3 -B -u server/api.py 8411 8412 "$id" "$state/state-3.json" &
echo "Extension folder: $PWD/dist/extension"
[ -z "${WSL_DISTRO_NAME:-}" ] || echo "In Windows:       $(wslpath -w "$PWD/dist/extension")"
echo "Run page:         http://127.0.0.1:8411/"
wait
