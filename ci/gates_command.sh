#!/usr/bin/env bash
# Product gate command for app-lastdb-gates (LastDB already on PATH).
# One shard per invocation. m1 covers offline order proofs and the
# disposable-node M0/M1 story on two devices. share covers empty shared-folder
# create and share create --folder from live content (including retry).
# move-roles covers file move both ways and RolesBox grants. Each shard
# brings up its own local relay; share and m1/move-roles also pair a second
# local device. Roles do not re-list on that second device.
set -euo pipefail

shard="${1:?usage: gates_command.sh <m1|share|move-roles>}"
case "$shard" in
  m1|share|move-roles) ;;
  *)
    echo "gates_command: unknown shard: $shard" >&2
    exit 2
    ;;
esac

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
python3 -B ci/proof.py --shard="$shard"
