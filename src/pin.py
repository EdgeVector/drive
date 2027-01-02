"""Pin a folder so its files stay on this device for offline use.

Pins are per device and live under the app data directory. They are not
synced. Pinning a folder downloads its current published files, including
subfolders. A FolderLink pin follows the shared or team-drive database and
keeps that whole tree. A pin on a parent folder also downloads files in
FolderLinks nested under that folder. Listing a pinned database downloads
files that arrived after the pin, and skips a file whose current version is
already placed, so a long-running watcher is not required.
Unpin removes the pin only; placed exports stay as a cache.
"""

from __future__ import annotations

import json

from drive import require_name
from errors import AppError
from files import _load_version
from links import folder_link
from pin_placed import (
    published_current, read_placed, remember_placed, unchanged_placed, write_placed)

from roles import can_read
from setting import data_dir
from tree import _visible, descendants_under, load_tree


PINS_FILE = "pins.json"


def pins_path(client):
    return data_dir(client) / PINS_FILE


def read_pins(client):
    path = pins_path(client)
    if not path.is_file():
        return []
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AppError("the LastDrive pins file is unreadable") from error
    if not isinstance(body, dict):
        raise AppError("the LastDrive pins file is not an object")
    rows = body.get("folders")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise AppError("the LastDrive pins file is not a list of folders")
    found = []
    for row in rows:
        if not isinstance(row, dict):
            raise AppError("the LastDrive pins file has an invalid folder")
        database = row.get("database")
        folder_id = row.get("folder_id")
        if not isinstance(database, str) or not database:
            raise AppError("the LastDrive pins file names an invalid database")
        if folder_id is None:
            folder_id = ""
        if not isinstance(folder_id, str):
            raise AppError("the LastDrive pins file names an invalid folder")
        name = row.get("name") if isinstance(row.get("name"), str) else ""
        source_database = row.get("source_database")
        if not isinstance(source_database, str) or not source_database:
            source_database = database
        source_folder_id = row.get("source_folder_id")
        if source_folder_id is None:
            source_folder_id = folder_id
        if not isinstance(source_folder_id, str):
            raise AppError("the LastDrive pins file names an invalid folder")
        found.append({
            "database": database,
            "folder_id": folder_id,
            "name": name,
            "source_database": source_database,
            "source_folder_id": source_folder_id,
        })
    return found


def write_pins(client, folders):
    path = pins_path(client)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"folders": list(folders)}
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    return body


def _pin_key(database, folder_id):
    return (database, folder_id or "")


def _resolve_pin_target(client, database, folder_id):
    """Map a folder in --db to the database and folder that hold its files."""
    database, _drive, items, _activity, _actions = load_tree(client, database)
    folder_id = folder_id if isinstance(folder_id, str) else ""
    if folder_id:
        node = items.get(folder_id)
        if node is None or node.get("kind") != "folder" or not _visible(items, node):
            raise AppError("no folder at that id")
        link = folder_link(client, database, folder_id)
        if link is not None:
            return {
                "database": link["database_id"],
                "folder_id": "",
                "name": node.get("name") or "",
                "source_database": database,
                "source_folder_id": folder_id,
            }
        return {
            "database": database,
            "folder_id": folder_id,
            "name": node.get("name") or "",
            "source_database": database,
            "source_folder_id": folder_id,
        }
    return {
        "database": database,
        "folder_id": "",
        "name": "",
        "source_database": database,
        "source_folder_id": "",
    }


def _local_files(client, database, folder_id):
    database, _drive, items, _activity, _actions = load_tree(client, database)
    folder_id = folder_id if isinstance(folder_id, str) else ""
    if folder_id:
        parent = items.get(folder_id)
        if parent is None or parent.get("kind") != "folder" or not _visible(items, parent):
            raise AppError("no folder at that id")
        ids = descendants_under(items, folder_id)
        nodes = [items[item_id] for item_id in ids if item_id in items]
    else:
        nodes = list(items.values())
    files = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("kind") != "file" or not _visible(items, node):
            continue
        files.append(node)
    files.sort(key=lambda node: (node.get("name") or "", node.get("id") or ""))
    return database, files, items


def _subtree_folders(items, folder_id):
    folder_id = folder_id if isinstance(folder_id, str) else ""
    found = []
    if folder_id:
        found.append(folder_id)
        ids = descendants_under(items, folder_id)
    else:
        ids = list(items)
    for item_id in ids:
        node = items.get(item_id)
        if isinstance(node, dict) and node.get("kind") == "folder" and _visible(items, node):
            found.append(item_id)
    return found


def _nested_link_targets(client, database, folder_id):
    """Files in FolderLinks under this pin that this device can still read."""
    database, _files, items = _local_files(client, database, folder_id)
    targets = []
    seen = set()
    for folder in _subtree_folders(items, folder_id):
        link = folder_link(client, database, folder)
        if link is None:
            continue
        linked = link.get("database_id")
        if not isinstance(linked, str) or linked in seen or not can_read(client, linked):
            continue
        seen.add(linked)
        _linked, files, _items = _local_files(client, linked, "")
        for node in files:
            targets.append((linked, node))
    return targets


def _files_under(client, database, folder_id):
    database, files, _items = _local_files(client, database, folder_id)
    targets = [(database, node) for node in files]
    targets.extend(_nested_link_targets(client, database, folder_id))
    return database, targets


def ensure_placed(client, database, file_id):
    """Place the current published version under the app data files folder."""
    return _load_version(client, database, file_id=file_id)


def download_pin(client, database, folder_id, *, strict=True):
    """Download every visible file under a pin target.

    A listing refresh skips a file whose current published version is already
    on disk at the recorded size. An explicit pin still checks size and SHA-256.
    """
    database, targets = _files_under(client, database, folder_id)
    placed = []
    cache = read_placed(client)
    trees = {}
    dirty = False
    for file_database, node in targets:
        try:
            info = None
            if not strict:
                current = published_current(client, file_database, node["id"], trees)
                info = unchanged_placed(
                    client, file_database, node["id"], current, cache)
            if info is None:
                info = ensure_placed(client, file_database, node["id"])
                remember_placed(cache, file_database, info)
                dirty = True
        except AppError:
            if strict:
                raise
            continue
        placed.append({
            "id": node["id"],
            "name": node.get("name") or "",
            "database": file_database,
            "sha256": info.get("sha256"),
            "size": info.get("size"),
            "version_id": info.get("version_id"),
        })
    if dirty:
        write_placed(client, cache)
    return {"database": database, "folder_id": folder_id or "", "files": placed}


def pin_folder(client, database, folder_id):
    folder_id = require_name(folder_id, "folder id")
    target = _resolve_pin_target(client, database, folder_id)
    downloaded = download_pin(
        client, target["database"], target["folder_id"], strict=True)
    folders = read_pins(client)
    key = _pin_key(target["database"], target["folder_id"])
    folders = [row for row in folders if _pin_key(row["database"], row["folder_id"]) != key]
    folders.append({
        "database": target["database"],
        "folder_id": target["folder_id"],
        "name": target["name"],
        "source_database": target["source_database"],
        "source_folder_id": target["source_folder_id"],
    })
    folders.sort(key=lambda row: (row["database"], row["folder_id"], row.get("name") or ""))
    write_pins(client, folders)
    return {
        "pinned": True,
        "database": target["database"],
        "folder_id": target["folder_id"],
        "name": target["name"],
        "source_database": target["source_database"],
        "source_folder_id": target["source_folder_id"],
        "files": downloaded["files"],
    }


def _database_id(client, database):
    selector = require_name(database, "database with --db")
    try:
        return client.database_id(selector)
    except AppError:
        return selector


def _source_matches(row, database_id, folder_id):
    source_database = row.get("source_database") or row["database"]
    source_folder_id = row.get("source_folder_id")
    if source_folder_id is None:
        source_folder_id = row["folder_id"]
    return source_database == database_id and source_folder_id == folder_id


def unpin_folder(client, database, folder_id):
    """Clear a pin from the saved record, even if the folder is no longer visible."""
    folder_id = require_name(folder_id, "folder id")
    database_id = _database_id(client, database)
    folders = read_pins(client)
    removed = None
    kept = []
    for row in folders:
        if removed is None and _source_matches(row, database_id, folder_id):
            removed = row
            continue
        kept.append(row)
    if removed is None:
        # FolderLink pins store the shared database; match the resolved target
        # when the source folder is still visible.
        try:
            target = _resolve_pin_target(client, database, folder_id)
        except AppError as error:
            raise AppError("that folder is not pinned on this device") from error
        key = _pin_key(target["database"], target["folder_id"])
        kept = []
        for row in folders:
            if removed is None and _pin_key(row["database"], row["folder_id"]) == key:
                removed = row
                continue
            kept.append(row)
    if removed is None:
        raise AppError("that folder is not pinned on this device")
    write_pins(client, kept)
    return {
        "pinned": False,
        "database": removed["database"],
        "folder_id": removed["folder_id"],
        "name": removed.get("name") or "",
        "source_database": removed.get("source_database") or removed["database"],
        "source_folder_id": removed.get("source_folder_id")
        if removed.get("source_folder_id") is not None
        else removed["folder_id"],
    }


def list_pins(client, database=None):
    folders = read_pins(client)
    if database is not None:
        database_id = _database_id(client, database)
        folders = [
            row for row in folders
            if row["database"] == database_id
            or (row.get("source_database") or row["database"]) == database_id
        ]
    # Refresh known pins when listing, so newly synced files download.
    refreshed = []
    for row in folders:
        try:
            downloaded = download_pin(
                client, row["database"], row["folder_id"], strict=False)
            refreshed.append({
                "database": row["database"],
                "folder_id": row["folder_id"],
                "name": row.get("name") or "",
                "source_database": row.get("source_database") or row["database"],
                "source_folder_id": row.get("source_folder_id")
                if row.get("source_folder_id") is not None
                else row["folder_id"],
                "files": len(downloaded["files"]),
            })
        except AppError:
            refreshed.append({
                "database": row["database"],
                "folder_id": row["folder_id"],
                "name": row.get("name") or "",
                "source_database": row.get("source_database") or row["database"],
                "source_folder_id": row.get("source_folder_id")
                if row.get("source_folder_id") is not None
                else row["folder_id"],
                "files": 0,
            })
    refreshed.sort(key=lambda row: (row["database"], row["folder_id"], row["name"]))
    return {"folders": refreshed}


def _pin_covers_database(client, row, database_id):
    if row["database"] == database_id:
        return True
    source_database = row.get("source_database") or row["database"]
    source_folder_id = row.get("source_folder_id")
    if source_folder_id is None:
        source_folder_id = row["folder_id"]
    if row["database"] != source_database:
        return False
    try:
        _database, _files, items = _local_files(client, source_database, source_folder_id)
    except AppError:
        return False
    for folder in _subtree_folders(items, source_folder_id):
        try:
            link = folder_link(client, source_database, folder)
        except AppError:
            continue
        if link is not None and link.get("database_id") == database_id:
            return True
    return False


def refresh_pins_for_database(client, database):
    """Download new files under pins of this database. Failures are skipped."""
    try:
        database_id = client.database_id(database) if database else None
    except AppError:
        database_id = database
    if not isinstance(database_id, str) or not database_id:
        return
    for row in read_pins(client):
        if not _pin_covers_database(client, row, database_id):
            continue
        try:
            download_pin(client, row["database"], row["folder_id"], strict=False)
        except AppError:
            continue
