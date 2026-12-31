#!/usr/bin/env bash
# Product gate command for app-lastdb-gates (LastDB already on PATH).
# M1-8: static checks, then the disposable-node proof that LastDrive stays off
# until it is turned on, creates one personal drive, writes one action, finds
# that same drive after a restart, rebuilds the folder tree, pairs a second
# local device, replays crossed moves, round-trips files from a private add
# snapshot, lists thumbnails, lists three versions of one file, keeps both
# offline edits as the original file and a conflict copy, trashes, restores,
# and deletes forever, opens text, images and PDFs on the second device after
# listings appear without downloading, and stops.
set -euo pipefail

test -n "${LASTDB_BIN:-}"
test -x "$LASTDB_BIN/lastdb"
test -x "$LASTDB_BIN/lastdbd"
test -n "${PEOPLE_SOURCE:-}"
test -d "$PEOPLE_SOURCE"

export PATH="$LASTDB_BIN:$PATH"
# People install prepare builds with cargo. Keep the toolchain on PATH.
if ! cargo --version >/dev/null 2>&1; then
  export PATH="${HOME}/.cargo/bin:${PATH}"
fi
if ! cargo --version >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
  prefix="$(brew --prefix rustup 2>/dev/null || true)"
  if [ -n "$prefix" ] && [ -d "${prefix}/bin" ]; then
    export PATH="${prefix}/bin:${PATH}"
  fi
fi
cargo --version >/dev/null

# macOS: /tmp and often $TMPDIR are symlinks; lastdb refuses those path components.
work="$(cd "${RUNNER_TEMP:?}" && pwd -P)"
export XDG_STATE_HOME="${XDG_STATE_HOME:-$work/lastdb-state}"
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-$work/pycache}"
mkdir -p "$XDG_STATE_HOME" "$PYTHONPYCACHEPREFIX"
export TMPDIR="$work"
export LASTDB_RELEASE_VERSION="${LASTDB_VERSION:?}"
export LASTDB_SOURCE_COMMIT="${LASTDB_REVISION:?}"
export LASTDB_CHANNEL="${LASTDB_CHANNEL:?}"

lastdb --version
python3 -B ci/proof.py --static
python3 -B ci/proof.py
