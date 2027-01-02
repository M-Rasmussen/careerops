#!/usr/bin/env bash
# Turns on the secret check before each commit, for this clone only: downloads a pinned Gitleaks into .tools/ (ignored by
# Git), checks its SHA-256, and points this repository's hooks at .githooks/. Nothing system-wide, no global Git setting.
# Update: change both values below, from the release's checksums file, and run it again.
# Turn off: git config --local --unset core.hooksPath
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
version=8.30.1
sha256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb

current="$(git config core.hooksPath || true)"
if [[ -n $current && $current != .githooks ]]; then
  echo "This repository already uses the hooks in '$current'. Nothing changed." >&2; exit 1
fi
if [[ -z $current && -n "$(find "$(git rev-parse --git-common-dir)/hooks" -type f ! -name '*.sample' 2>/dev/null)" ]]; then
  echo "Hooks in .git/hooks would stop running. Move them to .githooks/ first. Nothing changed." >&2; exit 1
fi

if [[ "$(.tools/gitleaks version 2>/dev/null || true)" != "$version" ]]; then
  if [[ "$(uname -s)-$(uname -m)" != Linux-x86_64 ]]; then
    command -v gitleaks >/dev/null || { echo "Install Gitleaks $version for this system first (github.com/gitleaks/gitleaks)." >&2; exit 1; }
  else
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
    curl -fsSL --max-time 120 -o "$tmp/gitleaks.tar.gz" \
      "https://github.com/gitleaks/gitleaks/releases/download/v$version/gitleaks_${version}_linux_x64.tar.gz"
    echo "$sha256  $tmp/gitleaks.tar.gz" | sha256sum --check --quiet
    tar -xzf "$tmp/gitleaks.tar.gz" -C "$tmp" gitleaks
    mkdir -p .tools && mv "$tmp/gitleaks" .tools/gitleaks
  fi
fi
git config --local core.hooksPath .githooks
echo "Secret check is on for this clone."
