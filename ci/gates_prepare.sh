#!/usr/bin/env bash
# Setup for LastDrive product gates (app-lastdb-gates setup-command).
# M0-4: fetch People. The command starts a disposable node with lastdb dev.
# Expects LASTDB_BIN and LASTDB_REVISION from the shared workflow.
set -euo pipefail

test -n "${LASTDB_BIN:-}"
test -n "${LASTDB_REVISION:-}"
[[ "$LASTDB_REVISION" =~ ^[0-9a-f]{40}$ ]]
test -x "$LASTDB_BIN/lastdb"
test -x "$LASTDB_BIN/lastdbd"

# People install prepare builds with cargo. macos-15 Actions does not source
# the login profile that records Homebrew rustup.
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

# shellcheck source=ci/fetch_people.sh
source ci/fetch_people.sh
test -n "${PEOPLE_SHA:-}"
test -n "${PEOPLE_VERSION:-}"
test -d people-source
people_abs="$(cd people-source && pwd)"
printf 'PEOPLE_SOURCE=%s\n' "$people_abs" >>"${GITHUB_ENV:?}"
export PEOPLE_SOURCE="$people_abs"

# People 5.x App Registry extract is source-only. Do not pre-run
# scripts/registry-prepare.sh here: --from-checkout hashes the tree first, and
# People's install prepare creates dist/people. Pre-building that binary makes
# prepare overwrite a tracked file ("installed tracked source changed").

# Keep `lastdb dev` in this file so app-ci-rules R2 sees the preferred start path.
# M0-4 command: lastdb dev check && lastdb dev up
echo "gates_prepare: LastDB programs ready at $LASTDB_BIN (revision $LASTDB_REVISION)"
echo "gates_prepare: People ${PEOPLE_VERSION} ${PEOPLE_SHA}"
