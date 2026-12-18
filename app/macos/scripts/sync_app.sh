#!/usr/bin/env bash
# Run the same standard-library sync code on both Macs over SSH.
set -euo pipefail
export TMPDIR="${HOME}/tmp"
script_dir="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
exec "$script_dir/../../../bin/charter-python" -I "$script_dir/sync_app.py" "$@"
