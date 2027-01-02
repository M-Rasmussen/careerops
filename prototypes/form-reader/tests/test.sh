#!/usr/bin/env bash
# Read-only checks on the source, then browser tests on fictional forms, in a container without a network. Uses the test image and
# node_modules of ../application-automation (its tests/test.sh and npm ci create them).
set -euo pipefail
cd "$(dirname "$0")/.."
run() { docker run --rm --init --ipc=host --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work:ro" \
  -v "$PWD/../application-automation/node_modules:/node_modules:ro" -w /work careerops-automation-prototype-tests "$@"; }
run node tests/readonly.mjs
run npx playwright test -c tests "$@"
