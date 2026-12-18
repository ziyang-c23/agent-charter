#!/usr/bin/env bash
# The SwiftPM-generated runner also needs -F on standalone Command Line Tools.
set -euo pipefail
export TMPDIR="$HOME/tmp"
mkdir -p "$TMPDIR"
cd "$(dirname "$0")/.."
scratch="$(mktemp -d "$HOME/tmp/work-switch-test-build.XXXXXX")"
trap 'rm -rf "$scratch"' EXIT
set -- --scratch-path "$scratch" "$@"
frameworks="$(xcode-select -p)/Library/Developer/Frameworks"
if [[ -d "$frameworks/Testing.framework" ]]; then
    swift test -Xswiftc -F"$frameworks" "$@"
else
    swift test "$@"
fi
