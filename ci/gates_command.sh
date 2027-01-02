#!/usr/bin/env bash
# Product gate command for app-lastdb-gates (LastDB already on PATH).
# One shard per invocation. m1 covers offline order proofs and the
# disposable-node M0/M1 story on two devices. share covers empty shared-folder
# create and share create --folder from live content (including retry).
# move covers file move both ways. roles covers RolesBox grants. team covers
# Org team drives. remove covers share remove / grant ending. link covers
# Deliver public-read links. Each shard brings up its own local relay; share,
# m1, and move also pair a second local device. Roles, team, remove, and link
# do not pair a second device.
set -euo pipefail

shard="${1:?usage: gates_command.sh <m1|share|move|roles|team|remove|link>}"
case "$shard" in
  m1|share|move|roles|team|remove|link) ;;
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
test -n "${CARGO_TARGET_DIR:-}"
test -x "$CARGO_TARGET_DIR/release/people"

export PATH="$LASTDB_BIN:$PATH"
# People install prepare builds with cargo. Keep the real toolchain available
# for the shim below, then answer later people builds from the prebuilt binary.
if ! cargo --version >/dev/null 2>&1; then
  export PATH="${HOME}/.cargo/bin:${PATH}"
fi
if ! cargo --version >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
  prefix="$(brew --prefix rustup 2>/dev/null || true)"
  if [ -n "$prefix" ] && [ -d "${prefix}/bin" ]; then
    export PATH="${prefix}/bin:${PATH}"
  fi
fi
real_cargo="$(command -v cargo)"
test -n "$real_cargo"

# Registry People is still 5.5.0 on stable and 5.7.0 on next. The link shard
# needs 5.7.1 public-read grants. Pin that People commit until the registry
# lists it; other shards keep the registry release.
if [ "$shard" = link ]; then
  # shellcheck source=ci/fetch_people_link.sh
  source ci/fetch_people_link.sh
  test -n "${PEOPLE_SOURCE:-}"
  test -d "$PEOPLE_SOURCE"
  test -x "$PEOPLE_SOURCE/dist/people"
  test -x "$CARGO_TARGET_DIR/release/people"
fi

# macOS: /tmp and often $TMPDIR are symlinks; lastdb refuses those path components.
work="$(cd "${RUNNER_TEMP:?}" && pwd -P)"
export XDG_STATE_HOME="${XDG_STATE_HOME:-$work/lastdb-state}"
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-$work/pycache}"
mkdir -p "$XDG_STATE_HOME" "$PYTHONPYCACHEPREFIX"
export TMPDIR="$work"
export LASTDB_RELEASE_VERSION="${LASTDB_VERSION:?}"
export LASTDB_SOURCE_COMMIT="${LASTDB_REVISION:?}"
export LASTDB_CHANNEL="${LASTDB_CHANNEL:?}"
# Proof-only short People grant length for the remove shard. Production
# grants keep People's 24h default; this env is unread outside that shard.
if [ "$shard" = remove ]; then
  export LASTDRIVE_PROOF_GRANT_LENGTH="${LASTDRIVE_PROOF_GRANT_LENGTH:-15s}"
fi

# Published People registry-prepare.sh always runs cargo build. lastdb
# also points CARGO_TARGET_DIR at the staged install copy, so later
# prepares cannot see the directory gates_prepare wrote. Copy that
# prebuilt binary into the staged target instead of compiling again.
prebuilt="$CARGO_TARGET_DIR/release/people"
shim_dir="$work/people-cargo-shim"
mkdir -p "$shim_dir"
cat >"$shim_dir/cargo" <<EOF
#!/usr/bin/env bash
set -euo pipefail
if [[ "\${1:-}" == build && " \$* " == *" --bin people "* && -x "$prebuilt" ]]; then
  mkdir -p "\${CARGO_TARGET_DIR:?}/release"
  cp "$prebuilt" "\$CARGO_TARGET_DIR/release/people"
  chmod 755 "\$CARGO_TARGET_DIR/release/people"
  exit 0
fi
exec "$real_cargo" "\$@"
EOF
chmod +x "$shim_dir/cargo"
export PATH="$shim_dir:$PATH"

lastdb --version
python3 -B ci/proof.py --static
python3 -B ci/proof.py --shard="$shard"
