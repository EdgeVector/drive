#!/usr/bin/env bash
# Product gate command for app-lastdb-gates (LastDB already on PATH).
# M0-1: static skeleton checks only. The disposable-node proof lands in M0-3.
set -euo pipefail

test -n "${LASTDB_BIN:-}"
test -x "$LASTDB_BIN/lastdb"
test -x "$LASTDB_BIN/lastdbd"

export PATH="$LASTDB_BIN:$PATH"
# macOS: /tmp and often $TMPDIR are symlinks; lastdb refuses those path components.
work="$(cd "${RUNNER_TEMP:?}" && pwd -P)"
export XDG_STATE_HOME="${XDG_STATE_HOME:-$work/lastdb-state}"
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-$work/pycache}"
mkdir -p "$XDG_STATE_HOME" "$PYTHONPYCACHEPREFIX"
export TMPDIR="$work"
export LASTDB_RELEASE_VERSION="${LASTDB_VERSION:?}"
export LASTDB_SOURCE_COMMIT="${LASTDB_REVISION:?}"
export LASTDB_CHANNEL="${LASTDB_CHANNEL:?}"

# Preferred start path for later milestones (keeps app-ci-rules R2 satisfied).
# M0-1 does not call it: lastdb dev up
lastdb --version
python3 -B ci/proof.py --static
