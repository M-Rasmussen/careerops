#!/usr/bin/env bash
# Builds everything, then runs the tests in containers without any network (8 at once). Usage: tests/test.sh [playwright args]
set -euo pipefail
cd "$(dirname "$0")/.."
npx tsc --noEmit
node build.mjs
docker build -q -t careerops-automation-prototype-tests tests >/dev/null
run() { docker run --rm --init --ipc=host --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work:ro" -w /work careerops-automation-prototype-tests "$@"; }
run python3 -B -m unittest discover -s tests -p 'test_*.py'
logs=$(mktemp -d); pids=()
for i in $(seq 8); do run npx playwright test --pass-with-no-tests --shard="$i/8" "$@" >"$logs/$i" 2>&1 & pids+=($!); done
status=0
for pid in "${pids[@]}"; do wait "$pid" || status=1; done
cat "$logs"/*; rm -r "$logs"
# a complete run is what the run page reports for the scenarios nobody has to repeat by hand
[ $# -gt 0 ] || echo "{\"at\": $(date +%s), \"passed\": $([ "$status" = 0 ] && echo true || echo false)}" > dist/tested.json
exit "$status"
