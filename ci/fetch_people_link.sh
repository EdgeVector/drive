#!/usr/bin/env bash
# Link and m2 shards. People 5.7.1 is the first release with
# `grant set/remove DB any`. Next already lists 5.7.1, so the nightly link
# and m2 shards keep that registry release. Stable still lists an older People,
# so only those stable shards pin the 5.7.1 source commit until the registry
# lists it there. Other shards keep the registry People from fetch_people.sh.
# When the fetched registry release is already 5.7.1 or newer, this script
# leaves that release in place.
set -euo pipefail

readonly PEOPLE_LINK_VERSION=5.7.1
readonly PEOPLE_LINK_SHA=e39d679199dc12f822be1ad23ed9f0c2b43b53fa

current="${PEOPLE_VERSION:-}"
if python3 - "$current" "$PEOPLE_LINK_VERSION" <<'PY'
import sys
def parts(text):
    bits = (text or "").split(".")
    if len(bits) < 3:
        return None
    try:
        return tuple(int(bit) for bit in bits[:3])
    except ValueError:
        return None
cur, need = parts(sys.argv[1]), parts(sys.argv[2])
raise SystemExit(0 if cur is not None and need is not None and cur >= need else 1)
PY
then
  echo "fetch_people_link: registry People ${current} is new enough"
  # Sourced by gates_command.sh. return lets the link or m2 proof continue.
  return 0
fi

test -n "${RUNNER_TEMP:-}"
test -n "${CARGO_TARGET_DIR:-}"
dest="${RUNNER_TEMP}/people-link-source"
rm -rf "$dest"
mkdir -p "$dest"
git -C "$dest" init -q
# repo-layer-check-ok: registry People is still older than 5.7.1; the link and m2 shards pin that source commit until the registry lists it (#51)
git -C "$dest" remote add origin https://github.com/EdgeVector/people.git
git -C "$dest" fetch --depth 1 origin "$PEOPLE_LINK_SHA"
git -C "$dest" checkout --detach FETCH_HEAD
test "$(git -C "$dest" rev-parse HEAD)" = "$PEOPLE_LINK_SHA"
version="$(python3 -c 'import json; print(json.load(open("'"$dest"'/lastdb-app.json"))["version"])')"
test "$version" = "$PEOPLE_LINK_VERSION"
echo "fetch_people_link: building People ${version} ${PEOPLE_LINK_SHA} for the link and m2 shards"
(cd "$dest" && bash scripts/registry-prepare.sh)
test -x "$dest/dist/people"
test -x "$CARGO_TARGET_DIR/release/people"
test "$("$dest/dist/people" --version)" = "people ${PEOPLE_LINK_VERSION}"
people_abs="$(cd "$dest" && pwd)"
export PEOPLE_SOURCE="$people_abs"
export PEOPLE_VERSION="$PEOPLE_LINK_VERSION"
export PEOPLE_SHA="$PEOPLE_LINK_SHA"
if [ -n "${GITHUB_ENV:-}" ]; then
  printf 'PEOPLE_SOURCE=%s\n' "$people_abs" >>"$GITHUB_ENV"
  printf 'PEOPLE_VERSION=%s\n' "$PEOPLE_LINK_VERSION" >>"$GITHUB_ENV"
  printf 'PEOPLE_SHA=%s\n' "$PEOPLE_LINK_SHA" >>"$GITHUB_ENV"
fi
echo "fetch_people_link: People ${PEOPLE_VERSION} ${PEOPLE_SHA} ready at $people_abs"
