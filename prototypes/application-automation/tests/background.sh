#!/usr/bin/env bash
# Three forms, each hidden for the given number of minutes (default 10), at the same time.
set -uo pipefail
cd "$(dirname "$0")/.."
status=0; pids=()
for scenario in answer change worker; do
  docker run --rm --init --ipc=host --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work:ro" -w /work \
    careerops-automation-prototype-tests node tests/background.mjs "$scenario" "${1:-10}" & pids+=($!)
done
for pid in "${pids[@]}"; do wait "$pid" || status=1; done
exit "$status"
