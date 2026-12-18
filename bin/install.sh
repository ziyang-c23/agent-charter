#!/bin/sh
set -eu
exec "$(dirname "$0")/charter" install "$@"
