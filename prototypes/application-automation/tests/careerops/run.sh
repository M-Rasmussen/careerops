#!/usr/bin/env bash
# CareerOps' real middleware against the real extension, without a network or a database. Needs the careerops-api image,
# and dist/ and the test image from tests/test.sh.
set -euo pipefail
cd "$(dirname "$0")/../.."
name=careerops-proto-mw
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
fake=(); for v in POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB; do fake+=(-e "$v=none"); done
docker run -d --name "$name" --network none --entrypoint python "${fake[@]}" -e POSTGRES_HOST=nowhere.invalid -e PYTHONPATH=/app \
  -v "$PWD/tests/careerops:/probe:ro" -w /app careerops-api:latest -B /probe/protected.py >/dev/null
timeout 70 docker run --rm --init --ipc=host --network "container:$name" --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work:ro" -w /work \
  careerops-automation-prototype-tests node tests/careerops/probe.mjs || docker logs "$name" | tail
