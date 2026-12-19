#!/bin/sh
set -eu
exec "$(dirname "$0")/charter" setup install "$@"
