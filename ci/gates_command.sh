#!/usr/bin/env bash
# Product gate command for app-lastdb-gates (LastDB already on PATH).
# One shard per invocation. m1 covers offline order proofs and the
# disposable-node M0/M1 story on two devices. share covers empty shared-folder
# create and share create --folder from live content (including retry).
# move covers file move both ways. roles covers RolesBox grants. Each shard
# brings up its own local relay; share, m1, and move also pair a second
# local device. Roles do not pair a second device.
set -euo pipefail

shard="${1:?usage: gates_command.sh <m1|share|move|roles>}"
case "$shard" in
  m1|share|move|roles) ;;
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
test -x "$PEOPLE_SOURCE/dist/people"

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

# gates_prepare already built People. Hide cargo so each app install
# reuses dist/people instead of running cargo build again.
path_without_cargo=""
old_ifs="$IFS"
IFS=:
for dir in $PATH; do
  [ -n "$dir" ] || continue
  if [ -x "$dir/cargo" ]; then
    continue
  fi
  if [ -n "$path_without_cargo" ]; then
    path_without_cargo="$path_without_cargo:$dir"
  else
    path_without_cargo="$dir"
  fi
done
IFS="$old_ifs"
export PATH="$path_without_cargo"
if command -v cargo >/dev/null 2>&1; then
  echo "gates_command: cargo still on PATH after filter" >&2
  exit 1
fi

lastdb --version
python3 -B ci/proof.py --static
python3 -B ci/proof.py --shard="$shard"
