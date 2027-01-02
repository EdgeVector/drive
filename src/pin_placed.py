"""Remember which pinned file versions this device already placed.

Automatic pin refresh uses this cache so a later listing skips a file whose
current published version is already on disk at the recorded size. Opening
and an explicit pin still check size and SHA-256.
"""

from __future__ import annotations

import json

from errors import AppError
from files import _published_for_file
from setting import data_dir
from tree import _visible, load_tree


PLACED_FILE = "pin-placed.json"


def placed_path(client):
    return data_dir(client) / PLACED_FILE


def read_placed(client):
    path = placed_path(client)
    if not path.is_file():
        return {}
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    files = body.get("files") if isinstance(body, dict) else None
    if not isinstance(files, dict):
        return {}
    found = {}
    for key, row in files.items():
        if not isinstance(key, str) or not isinstance(row, dict):
            continue
        version_id = row.get("version_id")
        digest = row.get("sha256")
        size = row.get("size")
        if not isinstance(version_id, str) or not version_id:
            continue
        if not _digest_name(digest):
            continue
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            continue
        found[key] = {"version_id": version_id, "sha256": digest, "size": size}
    return found


def write_placed(client, files):
    path = placed_path(client)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"files": dict(files)}
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    return body


def placed_key(database, file_id):
    return f"{database}:{file_id}"


def remember_placed(cache, database, info):
    cache[placed_key(database, info["file_id"])] = {
        "version_id": info["version_id"],
        "sha256": info["sha256"],
        "size": info["size"],
    }


def unchanged_placed(client, database, file_id, current, cache):
    """Return the cached placement when this version is already on disk."""
    row = cache.get(placed_key(database, file_id))
    if not isinstance(row, dict):
        return None
    digest = current.get("sha256")
    size = current.get("size")
    if row.get("version_id") != current.get("version_id"):
        return None
    if row.get("sha256") != digest or row.get("size") != size:
        return None
    if not _digest_name(digest) or not isinstance(size, int) or isinstance(size, bool):
        return None
    path = data_dir(client) / "files" / digest
    try:
        if not path.is_file() or path.stat().st_size != size:
            return None
    except OSError:
        return None
    return {
        "file_id": file_id,
        "version_id": current["version_id"],
        "size": size,
        "sha256": digest,
    }


def published_current(client, database, file_id, trees):
    """Current published version metadata. Does not fetch the attached file."""
    if database not in trees:
        trees[database] = load_tree(client, database)
    _database, drive, items, _activity, actions = trees[database]
    node = items.get(file_id)
    if node is None or node.get("kind") != "file" or not _visible(items, node):
        raise AppError("no file at that id")
    versions = _published_for_file(
        client, database, drive, file_id, node=node, actions=actions)
    if not versions:
        raise AppError("no version for that file")
    return versions[-1]


def _digest_name(digest):
    return (
        isinstance(digest, str)
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
    )
