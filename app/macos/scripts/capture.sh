#!/usr/bin/env bash
set -euo pipefail
export TMPDIR="$HOME/tmp" PYTHONDONTWRITEBYTECODE=1
mkdir -p "$TMPDIR"
cd "$(dirname "$0")/.."
scratch="$(mktemp -d "$HOME/tmp/work-switch-capture.XXXXXX")"
trap 'rm -rf "$scratch"' EXIT
export CHARTER_BIN=/usr/bin/false
sources=(Sources/Dashboard/*.swift)
for source in Sources/WorkSwitch/*.swift; do
  [[ "$source" == */main.swift ]] || sources+=("$source")
done
swiftc -parse-as-library "${sources[@]}" scripts/Capture.swift -o "$scratch/render"
shots="${SHOTS:-$HOME/tmp/work-switch-shots}"
../../bin/charter-python -B -I -c 'from pathlib import Path; import sys; Path(sys.argv[1]).resolve().relative_to(Path.home() / "tmp")' "$shots"
mkdir -p "$shots"
../../bin/charter-python -B -I ../gateway/scripts/render.py --fixtures > "$scratch/fixtures.json"
"$scratch/render" "$shots" < "$scratch/fixtures.json"
