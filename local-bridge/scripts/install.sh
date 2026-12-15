#!/usr/bin/env bash
# Public first-install entrypoint. All writers use the same coordinator.
set -euo pipefail
umask 077
[[ "$#" -eq 1 ]] || { echo 'Usage: install.sh REVIEWED_FULL_SHA' >&2; exit 1; }
KIT="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
exec python3 -I -B "$KIT/local-bridge/scripts/upgrade.py" install "$1"
