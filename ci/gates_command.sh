#!/usr/bin/env bash
# Product gate command for app-lastdb-gates (LastDB already on PATH).
# M2-4: static checks, the disposable-node M1 story on two devices, then shared
# folders through People: LastDrive stays off until it is turned on, creates one
# personal drive, writes one action, finds that same drive after a restart,
# rebuilds the folder tree, creates MoveBox, pairs a second local device, replays crossed moves,
# round-trips files, lists thumbnails, lists three versions, keeps both offline
# edits, trashes, restores, deletes forever, opens text, images and PDFs after
# listings appear without downloading, requires the same tree on both devices,
# asks People to create one empty shared database with a FolderLink in My Drive
# on both devices, then copies a live personal folder with subfolders and
# versions into another shared database and checks every hash, including a
# conflict copy whose original file moved out of that folder, copied media
# types that survive a rename, purge that leaves a pending personal snapshot,
# and a retry that clears the unfinished shared database and recopies the live
# source after a file was trashed, a file was moved out, and a conflict copy's
# original moved out, matching a clean share of that live source. A renamed
# conflict copy moved into a subfolder keeps that name and parent. Then file
# move copies a file both ways between personal and shared, verifies hashes,
# trashes the original only after those checks, and retries after an interrupted
# move by clearing the unfinished destination copy. Then RolesBox grants read,
# submit, and write to three synthetic people on the local relay, checks each
# allowed and refused action, and shows a waiting submit proposal without a
# second-device re-list in that section.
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
